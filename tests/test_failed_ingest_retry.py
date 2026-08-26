from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from tests.test_sqlite_faiss_consistency_regression import (
    _deterministic_embedding,
    _write_conversation,
    common,
    ingest,
)

import memory_service


class _FailOnSecondChunkInsert:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection
        self.chunk_inserts = 0
        self.rollback_called = False
        self.close_called = False

    def execute(self, sql, parameters=()):
        if sql.lstrip().upper().startswith("INSERT INTO CHUNKS"):
            self.chunk_inserts += 1
            if self.chunk_inserts == 2:
                raise RuntimeError("deliberate failure during second chunk insert")
        return self.connection.execute(sql, parameters)

    def commit(self):
        return self.connection.commit()

    def rollback(self):
        self.rollback_called = True
        return self.connection.rollback()

    def close(self):
        self.close_called = True
        return self.connection.close()

    def force_close(self):
        if not self.close_called:
            self.connection.rollback()
            self.connection.close()


class FailedIngestRetryRegressionTest(unittest.TestCase):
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
        self.connections_to_force_close = []

    def tearDown(self):
        for connection in self.connections_to_force_close:
            connection.force_close()
        common.CONFIG_PATH = self.original_config_path
        common.embedding = self.original_embedding
        self.temporary_directory.cleanup()

    def test_failed_file_remains_pending_until_a_later_poll_succeeds(self):
        conversation = self.conversations / "retry.conversation.json"
        _write_conversation(conversation, "retry-conversation", "original content")
        common.ensure_schema()
        ingest.ingest_file(conversation, rebuild=False)
        real_snapshot = memory_service.snapshot
        original_snapshot = real_snapshot(self.conversations)
        changed_text = "changed content that must remain pending"
        snapshot_call = 0

        def controlled_snapshot(folder):
            nonlocal snapshot_call
            snapshot_call += 1
            if snapshot_call == 1:
                return original_snapshot.copy()
            if snapshot_call == 2:
                _write_conversation(conversation, "retry-conversation", changed_text)
                changed_snapshot = real_snapshot(folder)
                return changed_snapshot
            if snapshot_call in (3, 4):
                self.assertIn(changed_text, conversation.read_text(encoding="utf-8"))
                return real_snapshot(folder)
            raise KeyboardInterrupt

        attempts = []
        real_ingest_file = ingest.ingest_file

        def fail_immediate_retries_then_ingest(path, rebuild=False):
            attempts.append(Path(path))
            if len(attempts) <= 4:
                raise RuntimeError(f"immediate retry {len(attempts)} failed")
            return real_ingest_file(Path(path), rebuild)

        with (
            mock.patch.object(memory_service, "snapshot", side_effect=controlled_snapshot),
            mock.patch.object(
                memory_service, "ingest_file", side_effect=fail_immediate_retries_then_ingest
            ) as ingest_mock,
            mock.patch.object(memory_service, "rebuild_faiss", return_value=1) as rebuild_mock,
            mock.patch.object(memory_service.time, "sleep", return_value=None),
        ):
            memory_service.resident(False)

        self.assertEqual(
            ingest_mock.call_count,
            5,
            "the unchanged file was abandoned after its four immediate retries",
        )
        self.assertEqual(rebuild_mock.call_count, 1)
        self.assertEqual(ingest_mock.call_args.args, (conversation, False))
        self.assertIn(changed_text, conversation.read_text(encoding="utf-8"))

    def test_ingest_exception_rolls_back_closes_and_releases_write_lock(self):
        conversation = self.conversations / "transaction.conversation.json"
        _write_conversation(conversation, "transaction-conversation", "preserved old row")
        common.ensure_schema()
        ingest.ingest_file(conversation, rebuild=False)

        with closing(sqlite3.connect(self.db_path)) as connection:
            original_rows = connection.execute(
                "SELECT id,text FROM chunks ORDER BY id"
            ).fetchall()
        self.assertEqual(original_rows, [(1, "preserved old row")])

        conversation.write_text(
            json.dumps(
                {
                    "id": "transaction-conversation",
                    "name": "transaction-conversation",
                    "messages": [
                        {"role": "user", "content": "replacement row one"},
                        {"role": "assistant", "content": "replacement row two"},
                    ],
                }
            ),
            encoding="utf-8",
        )

        real_connection = sqlite3.connect(self.db_path, timeout=0.1)
        real_connection.row_factory = sqlite3.Row
        wrapper = _FailOnSecondChunkInsert(real_connection)
        self.connections_to_force_close.append(wrapper)

        with mock.patch.object(ingest, "connect_db", return_value=wrapper):
            with self.assertRaisesRegex(RuntimeError, "second chunk insert"):
                ingest.ingest_file(conversation, rebuild=False)

        self.assertTrue(wrapper.rollback_called, "failed ingestion did not roll back")
        self.assertTrue(wrapper.close_called, "failed ingestion did not close its connection")

        with closing(sqlite3.connect(self.db_path, timeout=0.1)) as connection:
            rows_after_failure = connection.execute(
                "SELECT id,text FROM chunks ORDER BY id"
            ).fetchall()
            self.assertEqual(rows_after_failure, original_rows)
            connection.execute("BEGIN IMMEDIATE")
            connection.rollback()

        ingest.ingest_file(conversation, rebuild=False)
        with closing(sqlite3.connect(self.db_path, timeout=0.1)) as connection:
            final_rows = connection.execute(
                "SELECT text FROM chunks ORDER BY id"
            ).fetchall()
        self.assertEqual(final_rows, [("replacement row one",), ("replacement row two",)])


if __name__ == "__main__":
    unittest.main()
