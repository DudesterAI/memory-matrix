from __future__ import annotations

import io
import hashlib
import json
import multiprocessing
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests.test_sqlite_faiss_consistency_regression import common
from tests.test_sqlite_faiss_consistency_regression import (
    _deterministic_embedding,
    _write_conversation,
)

import memory_service
import portable_self_test
import run_resident
from writer_lock import acquire_writer_lock, release_writer_lock


def _run_manual_reconcile(config_path: str, result) -> None:
    common.CONFIG_PATH = Path(config_path)
    result.put(memory_service.reconcile_once())


class InstalledUserExperienceRegressionTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.temporary_directory.name)
        self.original_config_path = common.CONFIG_PATH

    def tearDown(self):
        common.CONFIG_PATH = self.original_config_path
        self.temporary_directory.cleanup()

    def _write_config(self) -> tuple[Path, dict]:
        conversations = self.temp / "Users" / "Test User" / "LM Studio Conversations"
        conversations.mkdir(parents=True, exist_ok=True)
        app_data = self.temp / "Local App Data" / "Memory Matrix"
        cfg = {
            "conversation_dir": str(conversations),
            "db_path": str(app_data / "data" / "memory.db"),
            "faiss_index_path": str(app_data / "index" / "memory.faiss"),
            "faiss_ids_path": str(app_data / "index" / "chunk_ids.json"),
            "faiss_manifest_path": str(app_data / "index" / "memory.manifest.json"),
            "lmstudio_embeddings_url": "http://127.0.0.1:1/unused",
            "embedding_model": "portable-deterministic-stub",
            "poll_seconds": 1,
            "chunk_chars": 1800,
            "chunk_overlap": 200,
            "hybrid_semantic_weight": 0.7,
            "hybrid_keyword_weight": 0.3,
            "default_top_k": 8,
        }
        config_path = app_data / "config.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps(cfg), encoding="utf-8")
        common.CONFIG_PATH = config_path
        return config_path, cfg

    def test_maintenance_menu_exposes_only_installed_administration_actions(self):
        output = io.StringIO()
        with (
            mock.patch("builtins.input", side_effect=("4", "0")),
            mock.patch.object(memory_service, "resident"),
            redirect_stdout(output),
        ):
            memory_service.menu()

        displayed = output.getvalue()
        self.assertIn("Memory Matrix Maintenance", displayed)
        self.assertIn("1. Status / Configuration Check", displayed)
        self.assertIn("2. Ingest / Reconcile Conversations", displayed)
        self.assertIn("3. Delete / Reset Derived Memory", displayed)
        self.assertIn("4. Exit", displayed)
        self.assertNotIn("RUN RESIDENT", displayed)

    def test_normal_resident_entry_is_direct_and_does_not_show_maintenance_menu(self):
        _config_path, cfg = self._write_config()
        output = io.StringIO()
        with (
            mock.patch.object(memory_service.time, "sleep", side_effect=KeyboardInterrupt),
            redirect_stdout(output),
        ):
            memory_service.resident(False)
        displayed = output.getvalue()
        self.assertIn("Memory Matrix resident running", displayed)
        self.assertIn(f"Watching: {cfg['conversation_dir']}", displayed)
        self.assertNotIn("Memory Matrix Maintenance", displayed)

    def test_normal_startup_offers_f2_then_defaults_to_one_resident(self):
        output = io.StringIO()
        with (
            mock.patch.object(run_resident, "maintenance_requested", return_value=False),
            mock.patch.object(run_resident.memory_service, "resident") as resident,
            mock.patch.object(run_resident.memory_service, "menu") as menu,
            redirect_stdout(output),
        ):
            self.assertEqual(run_resident.main(), 0)
        resident.assert_called_once_with(False)
        menu.assert_not_called()
        self.assertIn("Press F2 for Maintenance Menu", output.getvalue())

    def test_f2_startup_path_opens_maintenance_without_starting_resident(self):
        with (
            mock.patch.object(run_resident, "maintenance_requested", return_value=True),
            mock.patch.object(run_resident.memory_service, "resident") as resident,
            mock.patch.object(run_resident.memory_service, "menu") as menu,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(run_resident.main(), 0)
        menu.assert_called_once_with()
        resident.assert_not_called()

    def test_f2_poll_is_skipped_for_noninteractive_input(self):
        with (
            mock.patch.object(run_resident.sys.stdin, "isatty", return_value=False),
            mock.patch.object(run_resident.time, "sleep") as sleep,
        ):
            self.assertFalse(run_resident.maintenance_requested(timeout=4.0))
        sleep.assert_not_called()

    def test_windows_f2_detection_does_not_read_console_input(self):
        key_state = mock.Mock(side_effect=(0, 0, 0x0001))
        with (
            mock.patch.object(run_resident.os, "name", "nt"),
            mock.patch.object(run_resident.sys.stdin, "isatty", return_value=True),
            mock.patch.object(run_resident.sys.stdout, "isatty", return_value=True),
            mock.patch("ctypes.windll.user32.GetAsyncKeyState", key_state),
            mock.patch.object(
                run_resident.time, "monotonic", side_effect=(0.0, 0.0, 0.05)
            ),
            mock.patch.object(run_resident.time, "sleep"),
        ):
            self.assertTrue(run_resident.maintenance_requested(timeout=1.0))
        self.assertEqual(key_state.call_args_list, [mock.call(0x71)] * 3)

    def test_maintenance_status_is_read_only(self):
        config_path, cfg = self._write_config()
        common.ensure_schema()
        database = Path(cfg["db_path"])
        connection = sqlite3.connect(database)
        connection.execute(
            "INSERT INTO chunks(conversation_id,text,indexed_at) VALUES(?,?,?)",
            ("synthetic", "synthetic status content", "2026-01-01T00:00:00Z"),
        )
        connection.commit()
        connection.close()
        manifest = Path(cfg["faiss_manifest_path"])
        generation_connection = sqlite3.connect(database)
        generation = generation_connection.execute(
            "SELECT value FROM memory_meta WHERE key='memory_generation'"
        ).fetchone()[0]
        generation_connection.close()
        manifest.write_text(
            json.dumps(
                {
                    "format_version": 1,
                    "generation": generation,
                    "empty": True,
                    "vector_count": 0,
                    "dimension": None,
                }
            ),
            encoding="utf-8",
        )
        paths = (config_path, database, manifest, database.parent / "resident.lock")
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}
        output = io.StringIO()
        with (
            mock.patch.object(
                memory_service.installed_app.requests,
                "post",
                side_effect=OSError("offline test"),
                create=True,
            ),
            redirect_stdout(output),
        ):
            self.assertTrue(memory_service.status())
        after = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}
        self.assertEqual(after, before)
        displayed = output.getvalue()
        self.assertIn("Indexed conversations: 1", displayed)
        self.assertIn("Indexed chunks: 1", displayed)
        self.assertIn("Semantic state: current", displayed)
        self.assertIn("Writer ownership: available", displayed)

    def test_manual_reconcile_respects_global_writer_ownership(self):
        config_path, cfg = self._write_config()
        original_embedding = common.embedding
        common.embedding = _deterministic_embedding
        try:
            common.ensure_schema()
            conversation = Path(cfg["conversation_dir"]) / "synthetic.conversation.json"
            _write_conversation(conversation, "synthetic", "manual reconciliation content")
            source_hash = hashlib.sha256(conversation.read_bytes()).hexdigest()
            database = Path(cfg["db_path"])
            ownership = acquire_writer_lock(database)
            self.assertIsNotNone(ownership)
            try:
                context = multiprocessing.get_context("spawn")
                result = context.Queue()
                process = context.Process(
                    target=_run_manual_reconcile,
                    args=(str(config_path), result),
                )
                process.start()
                process.join(15)
                self.assertFalse(process.is_alive())
                self.assertEqual(process.exitcode, 0)
                self.assertFalse(result.get(timeout=2))
            finally:
                release_writer_lock(ownership)
            connection = sqlite3.connect(database)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 0)
            connection.close()

            self.assertTrue(memory_service.reconcile_once())
            connection = sqlite3.connect(database)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 1)
            connection.close()
            self.assertEqual(hashlib.sha256(conversation.read_bytes()).hexdigest(), source_hash)
        finally:
            common.embedding = original_embedding

    def test_maintenance_reset_delegates_to_canonical_reset_and_exit_is_inert(self):
        _config_path, cfg = self._write_config()
        with (
            mock.patch("builtins.input", side_effect=("3", "DELETE", "4")),
            mock.patch.object(
                memory_service.derived_reset,
                "reset_derived_memory",
                return_value=True,
            ) as reset,
            redirect_stdout(io.StringIO()),
        ):
            memory_service.menu()
        reset.assert_called_once_with(cfg)

        with (
            mock.patch("builtins.input", return_value="4"),
            mock.patch.object(memory_service, "status") as status,
            mock.patch.object(memory_service, "reconcile_once") as reconcile,
            mock.patch.object(memory_service, "delete_memory") as delete,
            redirect_stdout(io.StringIO()),
        ):
            memory_service.menu()
        status.assert_not_called()
        reconcile.assert_not_called()
        delete.assert_not_called()

    def test_portable_self_test_does_not_require_any_installed_or_live_config(self):
        missing_config = self.temp / "Programs" / "Memory Matrix" / "config.json"
        common.CONFIG_PATH = missing_config
        environment = {
            "LOCALAPPDATA": str(self.temp / "Local App Data"),
            "USERPROFILE": str(self.temp / "Users" / "Test User"),
        }
        with (
            mock.patch.dict(os.environ, environment, clear=False),
            mock.patch.object(portable_self_test, "STAGES", ()),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(portable_self_test.main(), 0)

    def test_portable_self_test_only_observes_live_derived_metadata_read_only(self):
        config_path, cfg = self._write_config()
        conversations = Path(cfg["conversation_dir"])
        source = conversations / "private.conversation.json"
        source.write_text('{"private":"must not be parsed"}', encoding="utf-8")
        database = Path(cfg["db_path"])
        index = Path(cfg["faiss_index_path"])
        ids = Path(cfg["faiss_ids_path"])
        manifest = Path(cfg["faiss_manifest_path"])
        for path, content in (
            (database, b"synthetic sqlite sentinel"),
            (index, b"synthetic faiss sentinel"),
            (ids, b"synthetic ids sentinel"),
            (manifest, b"synthetic manifest sentinel"),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        observed = (config_path, source, database, index, ids, manifest)
        before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in observed}
        scratch = self.temp / "Self Test Temporary Root"
        scratch.mkdir()
        environment = {
            "MEMORY_MATRIX_CONFIG_PATH": str(config_path),
            "LOCALAPPDATA": str(self.temp / "Local App Data"),
            "USERPROFILE": str(self.temp / "Users" / "Test User"),
        }
        with (
            mock.patch.dict(os.environ, environment, clear=False),
            mock.patch.object(portable_self_test, "STAGES", ()),
            mock.patch.object(portable_self_test.tempfile, "tempdir", str(scratch)),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(portable_self_test.main(), 0)
            self.assertEqual(portable_self_test.main(), 0)
        after = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in observed}
        self.assertEqual(after, before)
        self.assertEqual(list(scratch.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
