from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import numpy as np

from tests.test_sqlite_faiss_consistency_regression import (
    _write_conversation,
    common,
    ingest,
)

import derived_reset


FACT = "The calibration phrase is silver lighthouse."
QUERY = "remembered beacon"


def _portable_embedding(text: str, task: str = "document") -> np.ndarray:
    lowered = text.lower()
    if "silver lighthouse" in lowered or QUERY in lowered:
        return np.asarray([1.0, 0.0], dtype="float32")
    return np.asarray([0.0, 1.0], dtype="float32")


class PortableWorkflowTest(unittest.TestCase):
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
                    "faiss_manifest_path": str(self.manifest_path),
                    "lmstudio_embeddings_url": "http://127.0.0.1:1/unused",
                    "embedding_model": "portable-deterministic-stub",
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
        common.embedding = _portable_embedding

    def tearDown(self):
        common.CONFIG_PATH = self.original_config_path
        common.embedding = self.original_embedding
        self.temporary_directory.cleanup()

    def test_initial_ingestion_is_lexically_retrievable(self):
        chat_a = self.conversations / "chat-a.conversation.json"
        _write_conversation(chat_a, "chat-a", FACT)
        common.ensure_schema()
        ingest.ingest_file(chat_a, rebuild=False)

        with closing(sqlite3.connect(self.db_path)) as connection:
            rows = connection.execute(
                """SELECT c.text FROM chunks_fts f
                   JOIN chunks c ON c.id=f.rowid
                   WHERE chunks_fts MATCH ?""",
                ('"silver lighthouse"',),
            ).fetchall()
        self.assertEqual([row[0] for row in rows], [FACT])

    def test_cross_thread_retrieval_uses_semantic_control_flow(self):
        chat_a = self.conversations / "chat-a.conversation.json"
        chat_b = self.conversations / "chat-b.conversation.json"
        _write_conversation(chat_a, "chat-a", FACT)
        _write_conversation(
            chat_b,
            "chat-b",
            "This is a separate conversation about ordinary weather patterns.",
        )
        common.ensure_schema()
        ingest.ingest_file(chat_a, rebuild=False)
        ingest.ingest_file(chat_b, rebuild=False)
        common.rebuild_faiss(verbose=False)

        results, status = common.hybrid_search(QUERY, top_k=2, with_status=True)
        self.assertTrue(status["available"])
        self.assertEqual(results[0]["text"], FACT)
        self.assertEqual(Path(results[0]["source_path"]), chat_a)
        self.assertGreater(results[0]["semantic_score"], 0.99)

    def test_clean_rebuild_after_reset_restores_retrieval(self):
        chat_a = self.conversations / "chat-a.conversation.json"
        _write_conversation(chat_a, "chat-a", FACT)
        source_hash = hashlib.sha256(chat_a.read_bytes()).hexdigest()
        common.ensure_schema()
        ingest.ingest_file(chat_a, rebuild=True)

        derived_reset.reset_derived_memory(common.load_config())
        self.assertTrue(chat_a.exists())
        self.assertEqual(hashlib.sha256(chat_a.read_bytes()).hexdigest(), source_hash)
        with closing(sqlite3.connect(self.db_path)) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 0
            )

        ingest.ingest_file(chat_a, rebuild=True)
        results, status = common.hybrid_search(QUERY, top_k=1, with_status=True)
        self.assertTrue(status["available"])
        self.assertEqual(results[0]["text"], FACT)
        self.assertEqual(hashlib.sha256(chat_a.read_bytes()).hexdigest(), source_hash)


if __name__ == "__main__":
    unittest.main()
