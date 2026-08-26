from __future__ import annotations

import json
import pickle
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import closing
from pathlib import Path

import numpy as np


# The production module imports faiss and requests at module-import time.  This
# test supplies small, deterministic stand-ins so it needs neither third-party
# packages nor a live embedding endpoint.  No production behavior is changed.
fake_faiss = types.ModuleType("faiss")


class _IndexFlatIP:
    def __init__(self, dimension: int):
        self.dimension = dimension
        self.vectors = np.empty((0, dimension), dtype="float32")

    @property
    def ntotal(self) -> int:
        return int(self.vectors.shape[0])

    def add(self, vectors: np.ndarray) -> None:
        self.vectors = np.asarray(vectors, dtype="float32").copy()

    def search(self, queries: np.ndarray, limit: int):
        scores = np.asarray(queries, dtype="float32") @ self.vectors.T
        positions = np.argsort(-scores, axis=1)[:, :limit]
        ranked_scores = np.take_along_axis(scores, positions, axis=1)
        return ranked_scores.astype("float32"), positions.astype("int64")


def _normalize_l2(vectors: np.ndarray) -> None:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0] = 1
    vectors /= norms


def _write_index(index: _IndexFlatIP, path: str) -> None:
    with open(path, "wb") as handle:
        pickle.dump(index, handle)


def _read_index(path: str) -> _IndexFlatIP:
    with open(path, "rb") as handle:
        return pickle.load(handle)


fake_faiss.IndexFlatIP = _IndexFlatIP
fake_faiss.normalize_L2 = _normalize_l2
fake_faiss.write_index = _write_index
fake_faiss.read_index = _read_index
sys.modules.setdefault("faiss", fake_faiss)
sys.modules.setdefault("requests", types.ModuleType("requests"))

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import common  # noqa: E402
import ingest  # noqa: E402


OLD_TEXT = "oldsemanticanchor"
NEW_TEXT = "newlexicalanchor"


def _deterministic_embedding(text: str, task: str = "document") -> np.ndarray:
    lowered = text.lower()
    if OLD_TEXT in lowered:
        return np.asarray([1.0, 0.0], dtype="float32")
    if NEW_TEXT in lowered:
        return np.asarray([0.0, 1.0], dtype="float32")
    return np.asarray([-1.0, 0.0], dtype="float32")


def _write_conversation(path: Path, conversation_id: str, text: str) -> None:
    path.write_text(
        json.dumps(
            {
                "id": conversation_id,
                "name": conversation_id,
                "messages": [
                    {
                        "role": "user",
                        "createdAt": "2026-01-01T00:00:00Z",
                        "content": text,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


class SQLiteFaissConsistencyRegressionTest(unittest.TestCase):
    def test_stale_vector_must_not_resolve_through_a_reused_sqlite_id(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            temp = Path(temporary_directory)
            conversations = temp / "conversations"
            conversations.mkdir()
            db_path = temp / "data" / "memory.db"
            index_path = temp / "index" / "memory.faiss"
            ids_path = temp / "index" / "chunk_ids.json"
            config_path = temp / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "conversation_dir": str(conversations),
                        "db_path": str(db_path),
                        "faiss_index_path": str(index_path),
                        "faiss_ids_path": str(ids_path),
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

            original_config_path = common.CONFIG_PATH
            original_embedding = common.embedding
            common.CONFIG_PATH = config_path
            common.embedding = _deterministic_embedding
            try:
                first = conversations / "01-first.conversation.json"
                second = conversations / "02-second.conversation.json"
                _write_conversation(first, "conversation-a", "unrelated alpha text")
                _write_conversation(second, "conversation-b", OLD_TEXT)

                common.ensure_schema()
                ingest.ingest_file(first, rebuild=False)
                ingest.ingest_file(second, rebuild=False)
                common.rebuild_faiss(verbose=False)

                # A. The second conversation owns the highest SQLite chunk ID.
                with closing(sqlite3.connect(db_path)) as connection:
                    initial_rows = connection.execute(
                        "SELECT id, conversation_id, text FROM chunks ORDER BY id"
                    ).fetchall()
                self.assertEqual(
                    initial_rows,
                    [
                        (1, "conversation-a", "unrelated alpha text"),
                        (2, "conversation-b", OLD_TEXT),
                    ],
                )
                old_second_id = initial_rows[1][0]

                # B. The old semantic vector position maps to that highest ID.
                initial_index, initial_ids = common.load_faiss()
                query = _deterministic_embedding(OLD_TEXT, "query").reshape(1, -1)
                fake_faiss.normalize_L2(query)
                scores, positions = initial_index.search(query, 2)
                self.assertEqual(initial_ids, [1, old_second_id])
                self.assertEqual(initial_ids[int(positions[0][0])], old_second_id)
                self.assertAlmostEqual(float(scores[0][0]), 1.0)

                old_index_bytes = index_path.read_bytes()
                old_ids_bytes = ids_path.read_bytes()

                # Edit the highest-ID conversation.  ingest_file commits SQLite
                # before it calls rebuild_faiss, so a forced embedding failure
                # leaves the old index pair in place after the new rows commit.
                _write_conversation(second, "conversation-b", NEW_TEXT)

                def fail_rebuild_after_sqlite_commit(text: str, task: str = "document"):
                    raise RuntimeError("deliberate embedding failure after SQLite commit")

                common.embedding = fail_rebuild_after_sqlite_commit
                with self.assertRaisesRegex(
                    RuntimeError, "deliberate embedding failure after SQLite commit"
                ):
                    ingest.ingest_file(second, rebuild=True)

                # C. SQLite reused the deleted highest ID for different text.
                with closing(sqlite3.connect(db_path)) as connection:
                    edited_rows = connection.execute(
                        "SELECT id, conversation_id, text FROM chunks ORDER BY id"
                    ).fetchall()
                self.assertEqual(edited_rows[1], (old_second_id, "conversation-b", NEW_TEXT))

                # D. The failed rebuild did not replace FAISS or chunk_ids.json.
                self.assertEqual(index_path.read_bytes(), old_index_bytes)
                self.assertEqual(ids_path.read_bytes(), old_ids_bytes)
                self.assertEqual(json.loads(ids_path.read_text(encoding="utf-8")), [1, old_second_id])

                common.embedding = _deterministic_embedding

                # The lexical side reads current SQLite/FTS content.
                lexical_results = common.hybrid_search(NEW_TEXT, top_k=2)
                lexical_match = next(
                    result for result in lexical_results if result["id"] == old_second_id
                )
                self.assertEqual(lexical_match["text"], NEW_TEXT)
                self.assertGreater(lexical_match["keyword_score"], 0)

                # E. The stale old vector still maps through the reused numeric ID
                # to NEW_TEXT, even though NEW_TEXT was never embedded into this
                # index.  This safety invariant intentionally fails today.  A
                # consistency fix should suppress the stale semantic result (for
                # example by falling back to lexical-only retrieval), making the
                # same assertion pass.
                semantic_results = common.hybrid_search(OLD_TEXT, top_k=2)
                stale_resolution = next(
                    (
                        result
                        for result in semantic_results
                        if result["id"] == old_second_id
                        and result["semantic_score"] > 0.99
                        and result["text"] == NEW_TEXT
                    ),
                    None,
                )
                self.assertIsNone(
                    stale_resolution,
                    "stale FAISS vector for oldsemanticanchor resolved through reused "
                    "SQLite chunk ID 2 to newlexicalanchor, which was never embedded",
                )
            finally:
                common.CONFIG_PATH = original_config_path
                common.embedding = original_embedding


if __name__ == "__main__":
    unittest.main()
