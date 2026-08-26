from __future__ import annotations

import builtins
import importlib
import io
import json
import multiprocessing
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import closing,redirect_stdout
from pathlib import Path
from unittest import mock

from tests.test_sqlite_faiss_consistency_regression import (
    _deterministic_embedding,
    _write_conversation,
    common,
    ingest,
)

import memory_service


def _hold_resident(config_path: str, entered, release) -> None:
    common.CONFIG_PATH = Path(config_path)

    def hold_writer(seconds):
        entered.set()
        release.wait(10)
        raise KeyboardInterrupt

    with (
        mock.patch.object(memory_service, "snapshot", return_value={}),
        mock.patch.object(memory_service, "successful_source_versions", return_value={}),
        mock.patch.object(memory_service.time, "sleep", side_effect=hold_writer),
    ):
        memory_service.resident(False)


def _run_ingest_all(config_path: str, result) -> None:
    common.CONFIG_PATH = Path(config_path)
    common.embedding = _deterministic_embedding
    output = io.StringIO()
    try:
        with redirect_stdout(output):
            value = ingest.ingest_all()
        result.put(("ok", value, output.getvalue()))
    except Exception as exc:
        result.put(("error", type(exc).__name__, str(exc), output.getvalue()))


def _run_rebuild(config_path: str, result) -> None:
    common.CONFIG_PATH = Path(config_path)
    common.embedding = _deterministic_embedding
    output = io.StringIO()
    try:
        with redirect_stdout(output):
            value = common.rebuild_faiss(verbose=False)
        result.put(("ok", value, output.getvalue()))
    except Exception as exc:
        result.put(("error", type(exc).__name__, str(exc), output.getvalue()))


def _run_delete_memory(config_path: str, result) -> None:
    common.CONFIG_PATH = Path(config_path)
    output = io.StringIO()
    try:
        with (
            redirect_stdout(output),
            mock.patch.object(builtins, "input", return_value="DELETE"),
        ):
            value = memory_service.delete_memory()
        result.put(("ok", value, output.getvalue()))
    except Exception as exc:
        result.put(("error", type(exc).__name__, str(exc), output.getvalue()))


class _FakeFastMCP:
    def __init__(self, *args, **kwargs):
        pass

    def tool(self, function):
        return function

    def run(self):
        raise AssertionError("test must not start MCP stdio")


class GlobalWriterLockRegressionTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.temporary_directory.name)
        self.conversations = self.temp / "conversations"
        self.conversations.mkdir()
        self.db_path = self.temp / "data" / "memory.db"
        self.index_path = self.temp / "index" / "memory.faiss"
        self.ids_path = self.temp / "index" / "chunk_ids.json"
        self.manifest_path = self.temp / "index" / "memory.manifest.json"
        self.config_path = self.temp / "config.json"
        self.config_path.write_text(
            json.dumps(
                {
                    "conversation_dir": str(self.conversations),
                    "db_path": str(self.db_path),
                    "faiss_index_path": str(self.index_path),
                    "faiss_ids_path": str(self.ids_path),
                    "lmstudio_embeddings_url": "http://127.0.0.1:1/unused",
                    "embedding_model": "deterministic-test-stub",
                    "poll_seconds": 1,
                    "chunk_chars": 1800,
                    "chunk_overlap": 200,
                    "hybrid_semantic_weight": 0.7,
                    "hybrid_keyword_weight": 0.3,
                    "default_top_k": 8,
                }
            ),
            encoding="utf-8",
        )
        self.original_config_path = common.CONFIG_PATH
        self.original_embedding = common.embedding
        common.CONFIG_PATH = self.config_path
        common.embedding = _deterministic_embedding
        common.ensure_schema()
        self.context = multiprocessing.get_context("spawn")

    def tearDown(self):
        common.CONFIG_PATH = self.original_config_path
        common.embedding = self.original_embedding
        self.temporary_directory.cleanup()

    def _row_count(self):
        with closing(sqlite3.connect(self.db_path)) as connection:
            return connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]

    def _generation(self):
        with closing(sqlite3.connect(self.db_path)) as connection:
            return connection.execute(
                "SELECT value FROM memory_meta WHERE key='memory_generation'"
            ).fetchone()[0]

    def _start_resident(self):
        entered, release = self.context.Event(), self.context.Event()
        process = self.context.Process(
            target=_hold_resident,
            args=(str(self.config_path), entered, release),
        )
        process.start()
        self.assertTrue(entered.wait(5), "resident did not acquire writer ownership")
        return process, release

    def _run_process(self, target):
        result = self.context.Queue()
        process = self.context.Process(target=target, args=(str(self.config_path), result))
        process.start()
        process.join(10)
        if process.is_alive():
            process.terminate()
            process.join(5)
            self.fail("alternate writer did not fail promptly")
        self.assertEqual(process.exitcode, 0)
        return result.get(timeout=2)

    def _release_resident(self, process, release):
        release.set()
        process.join(5)
        if process.is_alive():
            process.terminate()
            process.join(5)
        self.assertEqual(process.exitcode, 0)

    def test_resident_blocks_one_time_ingest_then_ingest_succeeds_after_release(self):
        conversation = self.conversations / "alternate-ingest.conversation.json"
        _write_conversation(conversation, "alternate-ingest", "writer ingest anchor")
        resident, release = self._start_resident()
        generation_before = self._generation()
        try:
            blocked_result = self._run_process(_run_ingest_all)
            self.assertIn("derived-state writer is already running", blocked_result[-1])
            self.assertEqual(
                self._row_count(),
                0,
                f"one-time ingestion mutated SQLite while resident owned the lock: {blocked_result}",
            )
            self.assertEqual(self._generation(), generation_before)
            self.assertFalse(self.manifest_path.exists())
        finally:
            self._release_resident(resident, release)

        completed_result = self._run_process(_run_ingest_all)
        self.assertEqual(completed_result[0], "ok")
        self.assertEqual(self._row_count(), 1)
        self.assertTrue(self.manifest_path.exists())

    def test_resident_blocks_direct_rebuild_then_rebuild_succeeds_after_release(self):
        conversation = self.conversations / "alternate-rebuild.conversation.json"
        _write_conversation(conversation, "alternate-rebuild", "writer rebuild anchor")
        ingest.ingest_file(conversation, rebuild=False)
        self.assertFalse(self.manifest_path.exists())
        resident, release = self._start_resident()
        try:
            blocked_result = self._run_process(_run_rebuild)
            self.assertIn("derived-state writer is already running", blocked_result[-1])
            self.assertFalse(
                self.manifest_path.exists(),
                f"direct rebuild published a manifest while resident owned the lock: {blocked_result}",
            )
            self.assertFalse(self.index_path.exists())
            self.assertFalse(self.ids_path.exists())
        finally:
            self._release_resident(resident, release)

        completed_result = self._run_process(_run_rebuild)
        self.assertEqual(completed_result[0], "ok")
        self.assertTrue(self.manifest_path.exists())
        self.assertTrue(self.index_path.exists())
        self.assertTrue(self.ids_path.exists())

    def test_resident_blocks_reset_then_reset_succeeds_after_release(self):
        conversation = self.conversations / "alternate-reset.conversation.json"
        _write_conversation(conversation, "alternate-reset", "writer reset anchor")
        ingest.ingest_file(conversation, rebuild=True)
        generation_before = common.load_config()["faiss_manifest_path"]
        resident, release = self._start_resident()
        sqlite_generation_before = self._generation()
        protected_artifacts = {
            path: path.read_bytes()
            for path in (self.temp / "index").glob("*")
            if path.is_file()
        }
        try:
            blocked_result = self._run_process(_run_delete_memory)
            self.assertIn("derived-state writer is already running", blocked_result[-1])
            self.assertEqual(
                self._row_count(),
                1,
                f"reset cleared SQLite while resident owned the lock: {blocked_result}",
            )
            self.assertEqual(self._generation(), sqlite_generation_before)
            self.assertEqual(
                {path: path.read_bytes() for path in protected_artifacts},
                protected_artifacts,
                "reset changed derived artifacts while resident owned the lock",
            )
            self.assertTrue(Path(generation_before).exists())
        finally:
            self._release_resident(resident, release)

        completed_result = self._run_process(_run_delete_memory)
        self.assertEqual(completed_result[0], "ok")
        self.assertEqual(self._row_count(), 0)
        self.assertFalse(self.index_path.exists())
        self.assertFalse(self.ids_path.exists())

    def test_writer_ownership_releases_after_mutation_exception(self):
        broken = self.conversations / "broken.conversation.json"
        broken.write_text("not json", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            ingest.ingest_file(broken, rebuild=False)

        _write_conversation(broken, "recovered", "exception release anchor")
        self.assertEqual(ingest.ingest_file(broken, rebuild=False), 1)
        self.assertEqual(self._row_count(), 1)

    def test_mcp_retrieval_remains_available_while_writer_is_owned(self):
        conversation = self.conversations / "read-while-write.conversation.json"
        _write_conversation(conversation, "read-while-write", "read while writer anchor")
        ingest.ingest_file(conversation, rebuild=True)
        resident, release = self._start_resident()
        try:
            fake_fastmcp = types.ModuleType("fastmcp")
            fake_fastmcp.FastMCP = _FakeFastMCP
            with mock.patch.dict(sys.modules, {"fastmcp": fake_fastmcp}):
                sys.modules.pop("mcp_server", None)
                mcp_server = importlib.import_module("mcp_server")
                response = json.loads(mcp_server.search_memory("read while writer anchor", 8))
            self.assertEqual(response["results"][0]["text"], "read while writer anchor")
        finally:
            self._release_resident(resident, release)


if __name__ == "__main__":
    unittest.main()
