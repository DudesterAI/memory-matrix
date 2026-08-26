from __future__ import annotations

import hashlib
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


class RemovedConversationReconciliationRegressionTest(unittest.TestCase):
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

    def _rows(self):
        with closing(sqlite3.connect(self.db_path)) as connection:
            return connection.execute(
                "SELECT id,text,source_path FROM chunks ORDER BY id"
            ).fetchall()

    def test_deleted_source_is_removed_from_derived_memory(self):
        conversation = self.conversations / "deleted.conversation.json"
        _write_conversation(conversation, "deleted-conversation", "deletedanchor")
        ingest.ingest_file(conversation, rebuild=True)

        self.assertEqual(len(self._rows()), 1)
        initial_results, initial_status = common.hybrid_search(
            "deletedanchor", with_status=True)
        self.assertTrue(initial_status["available"])
        self.assertEqual(initial_results[0]["text"], "deletedanchor")

        real_snapshot = memory_service.snapshot
        snapshot_call = 0

        def controlled_snapshot(folder):
            nonlocal snapshot_call
            snapshot_call += 1
            if snapshot_call == 1:
                return real_snapshot(folder)
            if snapshot_call == 2:
                conversation.unlink()  # The test simulates LM Studio/user deletion.
                return real_snapshot(folder)
            if snapshot_call == 3:
                self.assertFalse(conversation.exists())
                return real_snapshot(folder)
            raise KeyboardInterrupt

        real_rebuild = memory_service.rebuild_faiss
        with (
            mock.patch.object(memory_service, "snapshot", side_effect=controlled_snapshot),
            mock.patch.object(memory_service, "rebuild_faiss", wraps=real_rebuild) as rebuild_mock,
            mock.patch.object(memory_service.time, "sleep", return_value=None),
        ):
            memory_service.resident(False)

        self.assertFalse(conversation.exists())
        self.assertEqual(
            self._rows(), [],
            "derived rows remained after the resident observed the deleted source path",
        )
        results, status = common.hybrid_search("deletedanchor", with_status=True)
        self.assertEqual(results, [])
        self.assertFalse(status["rebuild_required"])
        self.assertEqual(rebuild_mock.call_count, 1)

    def test_renamed_source_reconciles_old_path_before_ingesting_new_path(self):
        old_path = self.conversations / "old-name.conversation.json"
        new_path = self.conversations / "new-name.conversation.json"
        _write_conversation(old_path, "renamed-conversation", "renameanchor")
        source_hash = hashlib.sha256(old_path.read_bytes()).hexdigest()
        ingest.ingest_file(old_path, rebuild=True)

        self.assertEqual(self._rows()[0][2], str(old_path))
        real_snapshot = memory_service.snapshot
        snapshot_call = 0

        def controlled_snapshot(folder):
            nonlocal snapshot_call
            snapshot_call += 1
            if snapshot_call == 1:
                return real_snapshot(folder)
            if snapshot_call == 2:
                old_path.rename(new_path)  # The test simulates LM Studio/user rename.
                return real_snapshot(folder)
            if snapshot_call == 3:
                self.assertFalse(old_path.exists())
                self.assertTrue(new_path.exists())
                return real_snapshot(folder)
            raise KeyboardInterrupt

        real_rebuild = memory_service.rebuild_faiss
        with (
            mock.patch.object(memory_service, "snapshot", side_effect=controlled_snapshot),
            mock.patch.object(memory_service, "rebuild_faiss", wraps=real_rebuild) as rebuild_mock,
            mock.patch.object(memory_service.time, "sleep", return_value=None),
        ):
            memory_service.resident(False)

        self.assertFalse(old_path.exists())
        self.assertTrue(new_path.exists())
        self.assertEqual(hashlib.sha256(new_path.read_bytes()).hexdigest(), source_hash)
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1:], ("renameanchor", str(new_path)))
        results, status = common.hybrid_search("renameanchor", with_status=True)
        self.assertTrue(status["available"])
        self.assertEqual(results[0]["source_path"], str(new_path))
        self.assertEqual(rebuild_mock.call_count, 1)


if __name__ == "__main__":
    unittest.main()
