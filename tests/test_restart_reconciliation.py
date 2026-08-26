from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests.test_sqlite_faiss_consistency_regression import (
    _deterministic_embedding,
    _write_conversation,
    common,
    ingest,
)

import memory_service


INITIAL_MTIME_NS = 1_700_000_000_000_000_000
CHANGED_MTIME_NS = INITIAL_MTIME_NS + 10_000_000_000


def _set_mtime(path: Path, mtime_ns: int) -> None:
    os.utime(path, ns=(mtime_ns, mtime_ns))


class RestartReconciliationRegressionTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.temporary_directory.name)
        self.conversations = self.temp / "conversations"
        self.conversations.mkdir()
        self.db_path = self.temp / "data" / "memory.db"
        self.config_path = self.temp / "config.json"
        self.config_path.write_text(
            json.dumps(
                {
                    "conversation_dir": str(self.conversations),
                    "db_path": str(self.db_path),
                    "faiss_index_path": str(self.temp / "index" / "memory.faiss"),
                    "faiss_ids_path": str(self.temp / "index" / "chunk_ids.json"),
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

    def tearDown(self):
        common.CONFIG_PATH = self.original_config_path
        common.embedding = self.original_embedding
        self.temporary_directory.cleanup()

    def _snapshot(self):
        return memory_service.snapshot(self.conversations)

    def _generation(self):
        connection = common.connect_db()
        try:
            return common.memory_generation(connection)
        finally:
            connection.close()

    def _rows(self):
        with closing(sqlite3.connect(self.db_path)) as connection:
            return connection.execute(
                "SELECT text,source_path FROM chunks ORDER BY id"
            ).fetchall()

    def test_initial_ingest_failure_is_retried_on_a_later_poll(self):
        conversation = self.conversations / "initial-failure.conversation.json"
        _write_conversation(conversation, "initial-failure", "startup retry anchor")
        _set_mtime(conversation, INITIAL_MTIME_NS)
        unchanged = self._snapshot()
        snapshot_values = [unchanged.copy(), unchanged.copy(), KeyboardInterrupt()]
        attempts = []
        real_ingest_file = ingest.ingest_file

        def fail_startup_then_succeed(path, rebuild=False):
            attempts.append((Path(path), rebuild))
            if len(attempts) <= 4:
                raise RuntimeError(f"startup attempt {len(attempts)} failed")
            return real_ingest_file(Path(path), rebuild)

        with (
            mock.patch.object(memory_service, "snapshot", side_effect=snapshot_values),
            mock.patch.object(memory_service, "ingest_file", side_effect=fail_startup_then_succeed),
            mock.patch.object(ingest, "ingest_file", side_effect=fail_startup_then_succeed),
            mock.patch.object(memory_service, "rebuild_faiss", return_value=1),
            mock.patch.object(ingest, "rebuild_faiss", return_value=0),
            mock.patch.object(memory_service.time, "sleep", return_value=None),
        ):
            memory_service.resident(True)

        self.assertEqual(
            len(attempts),
            5,
            "startup marked the unchanged failed source current instead of retrying it",
        )
        self.assertEqual(self._rows(), [("startup retry anchor", str(conversation))])

    def test_pending_failed_version_survives_resident_restart(self):
        conversation = self.conversations / "restart-failure.conversation.json"
        _write_conversation(conversation, "restart-failure", "old successful version")
        _set_mtime(conversation, INITIAL_MTIME_NS)
        ingest.ingest_file(conversation, rebuild=False)
        original_snapshot = self._snapshot()
        real_snapshot = memory_service.snapshot

        first_snapshot_call = 0

        def first_resident_snapshot(folder):
            nonlocal first_snapshot_call
            first_snapshot_call += 1
            if first_snapshot_call == 1:
                return original_snapshot.copy()
            if first_snapshot_call == 2:
                _write_conversation(conversation, "restart-failure", "pending changed version")
                _set_mtime(conversation, CHANGED_MTIME_NS)
                return real_snapshot(folder)
            raise KeyboardInterrupt

        failed_attempts = []

        def fail_ingestion(path, rebuild=False):
            failed_attempts.append(Path(path))
            raise RuntimeError("deliberate pending ingestion failure")

        with (
            mock.patch.object(memory_service, "snapshot", side_effect=first_resident_snapshot),
            mock.patch.object(memory_service, "ingest_file", side_effect=fail_ingestion),
            mock.patch.object(memory_service, "rebuild_faiss", return_value=1),
            mock.patch.object(memory_service.time, "sleep", return_value=None),
        ):
            memory_service.resident(False)

        self.assertEqual(len(failed_attempts), 4)
        self.assertEqual(self._rows(), [("old successful version", str(conversation))])

        unchanged_pending = self._snapshot()
        second_snapshot_values = [
            unchanged_pending.copy(),
            unchanged_pending.copy(),
            KeyboardInterrupt(),
        ]
        real_ingest_file = ingest.ingest_file
        with (
            mock.patch.object(memory_service, "snapshot", side_effect=second_snapshot_values),
            mock.patch.object(memory_service, "ingest_file", wraps=real_ingest_file) as retry_mock,
            mock.patch.object(memory_service, "rebuild_faiss", return_value=1),
            mock.patch.object(memory_service.time, "sleep", return_value=None),
        ):
            memory_service.resident(False)

        self.assertEqual(
            retry_mock.call_count,
            1,
            "the unchanged pending file was forgotten when the resident restarted",
        )
        self.assertEqual(self._rows(), [("pending changed version", str(conversation))])

    def test_deletion_while_stopped_is_reconciled_at_startup(self):
        conversation = self.conversations / "offline-delete.conversation.json"
        _write_conversation(conversation, "offline-delete", "offline deletion anchor")
        _set_mtime(conversation, INITIAL_MTIME_NS)
        ingest.ingest_file(conversation, rebuild=True)
        generation_before = self._generation()

        conversation.unlink()  # Simulates LM Studio or the user deleting the source while stopped.
        with mock.patch.object(memory_service.time, "sleep", side_effect=KeyboardInterrupt):
            memory_service.resident(False)

        self.assertFalse(conversation.exists())
        self.assertEqual(
            self._rows(),
            [],
            "startup did not reconcile the source path that disappeared while stopped",
        )
        self.assertNotEqual(self._generation(), generation_before)
        results, status = common.hybrid_search("offline deletion anchor", with_status=True)
        self.assertEqual(results, [])
        self.assertFalse(status["rebuild_required"])

    def test_rename_while_stopped_reconciles_old_path_before_new_path(self):
        old_path = self.conversations / "offline-old.conversation.json"
        new_path = self.conversations / "offline-new.conversation.json"
        _write_conversation(old_path, "offline-rename", "offline rename anchor")
        _set_mtime(old_path, INITIAL_MTIME_NS)
        source_hash = hashlib.sha256(old_path.read_bytes()).hexdigest()
        ingest.ingest_file(old_path, rebuild=True)
        generation_before = self._generation()

        old_path.rename(new_path)  # Simulates LM Studio or the user renaming while stopped.
        with mock.patch.object(memory_service.time, "sleep", side_effect=KeyboardInterrupt):
            memory_service.resident(False)

        self.assertFalse(old_path.exists())
        self.assertTrue(new_path.exists())
        self.assertEqual(hashlib.sha256(new_path.read_bytes()).hexdigest(), source_hash)
        self.assertEqual(
            self._rows(),
            [("offline rename anchor", str(new_path))],
            "startup did not remove the old path before ingesting the renamed source",
        )
        self.assertNotEqual(self._generation(), generation_before)
        results, status = common.hybrid_search("offline rename anchor", with_status=True)
        self.assertTrue(status["available"])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["source_path"], str(new_path))

    def test_legacy_chunks_are_migrated_as_needing_one_safe_reingest(self):
        conversation = self.conversations / "legacy.conversation.json"
        _write_conversation(conversation, "legacy", "legacy migration anchor")
        _set_mtime(conversation, INITIAL_MTIME_NS)
        ingest.ingest_file(conversation, rebuild=False)

        with closing(sqlite3.connect(self.db_path)) as connection:
            connection.execute("DROP TABLE source_files")
            connection.commit()

        common.ensure_schema()
        with closing(sqlite3.connect(self.db_path)) as connection:
            migrated = connection.execute(
                "SELECT source_path,source_mtime_ns,source_size FROM source_files"
            ).fetchall()
        self.assertEqual(migrated, [(str(conversation), None, None)])

        with mock.patch.object(memory_service.time, "sleep", side_effect=KeyboardInterrupt):
            memory_service.resident(False)

        with closing(sqlite3.connect(self.db_path)) as connection:
            upgraded = connection.execute(
                "SELECT source_path,source_mtime_ns,source_size FROM source_files"
            ).fetchall()
        stat = conversation.stat()
        self.assertEqual(upgraded, [(str(conversation), stat.st_mtime_ns, stat.st_size)])
        self.assertEqual(self._rows(), [("legacy migration anchor", str(conversation))])

    def test_unavailable_source_directory_preserves_memory_and_retries(self):
        conversation = self.conversations / "temporarily-unavailable.conversation.json"
        _write_conversation(conversation, "temporarily-unavailable", "storage anchor")
        _set_mtime(conversation, INITIAL_MTIME_NS)
        ingest.ingest_file(conversation, rebuild=True)
        generation_before = self._generation()
        parked = self.temp / "parked-conversations"
        self.conversations.rename(parked)  # The test simulates unavailable source storage.
        sleep_call = 0

        def restore_then_stop(seconds):
            nonlocal sleep_call
            sleep_call += 1
            if sleep_call == 1:
                parked.rename(self.conversations)
                return None
            raise KeyboardInterrupt

        output = io.StringIO()
        with (
            redirect_stdout(output),
            mock.patch.object(memory_service.time, "sleep", side_effect=restore_then_stop),
        ):
            memory_service.resident(False)

        self.assertIn("[SOURCE UNAVAILABLE]", output.getvalue())
        self.assertIn("Stored memory was not changed; retrying", output.getvalue())
        self.assertEqual(self._generation(), generation_before)
        self.assertEqual(self._rows(), [("storage anchor", str(conversation))])
        self.assertTrue(conversation.exists())


if __name__ == "__main__":
    unittest.main()
