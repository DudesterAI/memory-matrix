from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

import numpy as np

from tests.test_sqlite_faiss_consistency_regression import (
    NEW_TEXT,
    OLD_TEXT,
    _deterministic_embedding,
    _write_conversation,
    common,
    ingest,
)


class ConsistencyGenerationTest(unittest.TestCase):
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
        self.first = self.conversations / "01-first.conversation.json"
        self.second = self.conversations / "02-second.conversation.json"
        _write_conversation(self.first, "conversation-a", "unrelated alpha text")
        _write_conversation(self.second, "conversation-b", OLD_TEXT)
        common.ensure_schema()
        ingest.ingest_file(self.first, rebuild=False)
        ingest.ingest_file(self.second, rebuild=False)
        common.rebuild_faiss(verbose=False)

    def tearDown(self):
        common.CONFIG_PATH = self.original_config_path
        common.embedding = self.original_embedding
        self.temporary_directory.cleanup()

    def _manifest(self):
        return json.loads(self.manifest_path.read_text(encoding="utf-8"))

    def _generation_files(self):
        manifest = self._manifest()
        return (self.manifest_path.parent / manifest["index_file"],
                self.manifest_path.parent / manifest["ids_file"])

    def _sqlite_generation(self):
        with closing(sqlite3.connect(self.db_path)) as connection:
            return connection.execute(
                "SELECT value FROM memory_meta WHERE key='memory_generation'"
            ).fetchone()[0]

    def test_successful_generation_supports_semantic_search(self):
        results, status = common.hybrid_search(OLD_TEXT, top_k=2, with_status=True)
        self.assertTrue(status["available"])
        self.assertEqual(results[0]["text"], OLD_TEXT)
        self.assertGreater(results[0]["semantic_score"], 0.99)
        self.assertEqual(self._manifest()["generation"], self._sqlite_generation())

    def test_sqlite_newer_than_manifest_uses_lexical_fallback(self):
        _write_conversation(self.second, "conversation-b", NEW_TEXT)
        ingest.ingest_file(self.second, rebuild=False)

        results, status = common.hybrid_search(NEW_TEXT, top_k=2, with_status=True)

        self.assertFalse(status["available"])
        self.assertTrue(status["rebuild_required"])
        self.assertIn("SQLite memory is newer", status["diagnostic"])
        self.assertEqual(results[0]["text"], NEW_TEXT)
        self.assertGreater(results[0]["keyword_score"], 0)
        self.assertEqual(results[0]["semantic_score"], 0)

    def test_faiss_count_mismatch_uses_lexical_fallback(self):
        _, generation_ids = self._generation_files()
        ids_document = json.loads(generation_ids.read_text(encoding="utf-8"))
        ids_document["ids"].pop()
        generation_ids.write_text(json.dumps(ids_document), encoding="utf-8")
        manifest = self._manifest()
        manifest["ids_sha256"] = common._sha256_file(generation_ids)
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        results, status = common.hybrid_search(OLD_TEXT, top_k=2, with_status=True)

        self.assertFalse(status["available"])
        self.assertIn("vector count", status["diagnostic"])
        self.assertFalse(any(result["semantic_score"] for result in results))

    def test_missing_or_corrupt_id_map_uses_lexical_fallback(self):
        for mode in ("missing", "corrupt"):
            with self.subTest(mode=mode):
                _, generation_ids = self._generation_files()
                original = generation_ids.read_bytes()
                try:
                    if mode == "missing":
                        generation_ids.unlink()
                    else:
                        generation_ids.write_text("{not-json", encoding="utf-8")
                    _, status = common.hybrid_search(OLD_TEXT, top_k=2, with_status=True)
                    self.assertFalse(status["available"])
                    self.assertTrue(status["rebuild_required"])
                finally:
                    generation_ids.parent.mkdir(parents=True, exist_ok=True)
                    generation_ids.write_bytes(original)

    def test_missing_or_corrupt_faiss_file_uses_lexical_fallback(self):
        for mode in ("missing", "corrupt"):
            with self.subTest(mode=mode):
                generation_index, _ = self._generation_files()
                original = generation_index.read_bytes()
                try:
                    if mode == "missing":
                        generation_index.unlink()
                    else:
                        generation_index.write_bytes(b"not-a-faiss-index")
                    _, status = common.hybrid_search(OLD_TEXT, top_k=2, with_status=True)
                    self.assertFalse(status["available"])
                    self.assertTrue(status["rebuild_required"])
                finally:
                    generation_index.parent.mkdir(parents=True, exist_ok=True)
                    generation_index.write_bytes(original)

    def test_interrupted_rebuild_does_not_publish_incomplete_generation(self):
        old_manifest = self.manifest_path.read_bytes()
        _write_conversation(self.second, "conversation-b", NEW_TEXT)
        ingest.ingest_file(self.second, rebuild=False)

        with mock.patch.object(
            common, "_publish_manifest",
            side_effect=RuntimeError("deliberate interruption before manifest publication"),
        ):
            with self.assertRaisesRegex(RuntimeError, "deliberate interruption"):
                common.rebuild_faiss(verbose=False)

        self.assertEqual(self.manifest_path.read_bytes(), old_manifest)
        results, status = common.hybrid_search(NEW_TEXT, top_k=2, with_status=True)
        self.assertFalse(status["available"])
        self.assertEqual(results[0]["text"], NEW_TEXT)
        self.assertGreater(results[0]["keyword_score"], 0)
        self.assertEqual(results[0]["semantic_score"], 0)

    def test_query_dimension_mismatch_uses_lexical_fallback(self):
        common.embedding = lambda text, task="document": np.asarray(
            [1.0, 0.0, 0.0], dtype="float32")

        results, status = common.hybrid_search(OLD_TEXT, top_k=2, with_status=True)

        self.assertFalse(status["available"])
        self.assertIn("query validation failed", status["diagnostic"])
        self.assertEqual(results[0]["text"], OLD_TEXT)
        self.assertGreater(results[0]["keyword_score"], 0)
        self.assertEqual(results[0]["semantic_score"], 0)

    def test_successful_replacement_generation_restores_semantic_search(self):
        old_manifest = self._manifest()
        old_index = self.manifest_path.parent / old_manifest["index_file"]
        old_ids = self.manifest_path.parent / old_manifest["ids_file"]
        _write_conversation(self.second, "conversation-b", NEW_TEXT)
        ingest.ingest_file(self.second, rebuild=False)
        common.rebuild_faiss(verbose=False)

        results, status = common.hybrid_search(NEW_TEXT, top_k=2, with_status=True)

        self.assertTrue(status["available"])
        replacement = next(result for result in results if result["text"] == NEW_TEXT)
        self.assertGreater(replacement["semantic_score"], 0.99)
        self.assertEqual(self._manifest()["generation"], self._sqlite_generation())
        self.assertNotEqual(self._manifest()["generation"], old_manifest["generation"])
        self.assertTrue(old_index.exists(), "last known-good FAISS generation was deleted")
        self.assertTrue(old_ids.exists(), "last known-good ID-map generation was deleted")


if __name__ == "__main__":
    unittest.main()
