from __future__ import annotations

import builtins
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing,redirect_stdout
from pathlib import Path
from unittest import mock

from tests.test_sqlite_faiss_consistency_regression import (
    NEW_TEXT,
    OLD_TEXT,
    _deterministic_embedding,
    _write_conversation,
    common,
    ingest,
)

import memory_service
import derived_reset


class CompleteDerivedMemoryResetRegressionTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.temporary_directory.name)
        self.conversations = self.temp / "conversations"
        self.conversations.mkdir()
        self.db_path = self.temp / "data" / "memory.db"
        self.index_dir = self.temp / "index"
        self.index_path = self.index_dir / "memory.faiss"
        self.ids_path = self.index_dir / "chunk_ids.json"
        self.manifest_path = self.index_dir / "memory.manifest.json"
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

    def tearDown(self):
        common.CONFIG_PATH = self.original_config_path
        common.embedding = self.original_embedding
        self.temporary_directory.cleanup()

    def test_confirmed_reset_removes_every_historical_derived_artifact(self):
        conversation = self.conversations / "private.conversation.json"
        _write_conversation(conversation, "private-conversation", OLD_TEXT)
        ingest.ingest_file(conversation, rebuild=True)

        _write_conversation(conversation, "private-conversation", NEW_TEXT)
        ingest.ingest_file(conversation, rebuild=True)
        source_hash = hashlib.sha256(conversation.read_bytes()).hexdigest()

        generation_indexes = list(self.index_dir.glob("memory.*.faiss"))
        generation_ids = list(self.index_dir.glob("chunk_ids.*.json"))
        self.assertGreaterEqual(len(generation_indexes), 2)
        self.assertGreaterEqual(len(generation_ids), 2)
        self.assertTrue(self.manifest_path.exists())
        self.assertTrue(self.index_path.exists())
        self.assertTrue(self.ids_path.exists())
        interrupted_generation = "a" * 32
        interrupted_temp = "b" * 32
        (self.index_dir / (
            f".memory.{interrupted_generation}.faiss.{interrupted_temp}.tmp"
        )).write_bytes(b"partial private vector data")
        (self.index_dir / (
            f".chunk_ids.{interrupted_generation}.json.{interrupted_temp}.tmp"
        )).write_text("[private-id-map]", encoding="utf-8")
        (self.index_dir / (
            f".memory.manifest.json.{interrupted_temp}.tmp"
        )).write_text("{partial-private-manifest}", encoding="utf-8")
        Path(str(self.db_path) + "-wal").write_bytes(b"old private wal data")
        Path(str(self.db_path) + "-shm").write_bytes(b"old private shm data")

        with mock.patch.object(builtins, "input", return_value="DELETE"):
            reset_succeeded = memory_service.delete_memory()

        self.assertTrue(reset_succeeded)
        self.assertTrue(conversation.exists())
        self.assertEqual(hashlib.sha256(conversation.read_bytes()).hexdigest(), source_hash)
        with closing(sqlite3.connect(self.db_path)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 0)
        self.assertFalse(Path(str(self.db_path) + "-wal").exists())
        self.assertFalse(Path(str(self.db_path) + "-shm").exists())

        remaining = sorted(path.name for path in self.index_dir.iterdir() if path.is_file())
        self.assertEqual(
            remaining,
            [],
            "confirmed reset retained historical semantic generations or their manifest",
        )

    def test_failed_artifact_deletion_is_reported_and_database_is_not_recreated(self):
        conversation = self.conversations / "undeletable.conversation.json"
        _write_conversation(conversation, "undeletable", OLD_TEXT)
        source_hash = hashlib.sha256(conversation.read_bytes()).hexdigest()
        ingest.ingest_file(conversation, rebuild=True)
        real_remove = derived_reset._remove_derived_file

        def fail_manifest_removal(path):
            if Path(path) == self.manifest_path:
                raise PermissionError("deliberately locked manifest")
            return real_remove(path)

        output = io.StringIO()
        with (
            redirect_stdout(output),
            mock.patch.object(builtins, "input", return_value="DELETE"),
            mock.patch.object(
                derived_reset, "_remove_derived_file", side_effect=fail_manifest_removal
            ),
            mock.patch.object(derived_reset, "_ensure_schema") as ensure_mock,
        ):
            reset_succeeded = memory_service.delete_memory()

        self.assertFalse(reset_succeeded)
        self.assertIn("[DELETE FAILED]", output.getvalue())
        self.assertIn("deliberately locked manifest", output.getvalue())
        ensure_mock.assert_not_called()
        self.assertFalse(self.db_path.exists(), "empty SQLite was recreated after deletion failed")
        self.assertTrue(self.manifest_path.exists())
        self.assertTrue(conversation.exists())
        self.assertEqual(hashlib.sha256(conversation.read_bytes()).hexdigest(), source_hash)

        ownership = memory_service.acquire_resident_lock()
        self.assertIsNotNone(ownership, "writer ownership remained held after reset failure")
        memory_service.release_resident_lock(ownership)

    def test_canonical_reset_can_finish_without_recreating_sqlite_for_uninstall(self):
        conversation = self.conversations / "uninstall.conversation.json"
        _write_conversation(conversation, "uninstall", OLD_TEXT)
        source_hash = hashlib.sha256(conversation.read_bytes()).hexdigest()
        ingest.ingest_file(conversation, rebuild=True)

        self.assertTrue(derived_reset.reset_derived_memory(common.load_config(), recreate=False))

        self.assertFalse(self.db_path.exists())
        self.assertFalse(Path(str(self.db_path) + "-wal").exists())
        self.assertFalse(Path(str(self.db_path) + "-shm").exists())
        self.assertFalse(self.manifest_path.exists())
        self.assertFalse(any(self.index_dir.glob("memory.*.faiss")))
        self.assertFalse(any(self.index_dir.glob("chunk_ids.*.json")))
        self.assertTrue(conversation.exists())
        self.assertEqual(hashlib.sha256(conversation.read_bytes()).hexdigest(), source_hash)


if __name__ == "__main__":
    unittest.main()
