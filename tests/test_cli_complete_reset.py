from __future__ import annotations

import builtins
import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for entry in (str(ROOT), str(SCRIPTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from tests.test_sqlite_faiss_consistency_regression import common
import create_memory_matrix_db
import derived_reset
import memory_service


class CliCompleteResetRegressionTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.temporary_directory.name)
        self.conversations = self.temp / "conversations"
        self.conversations.mkdir()
        self.db_path = self.temp / "data" / "memory.db"
        self.index_dir = self.temp / "index"
        self.index_dir.mkdir()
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
                    "faiss_manifest_path": str(self.manifest_path),
                    "lmstudio_embeddings_url": "http://127.0.0.1:1/unused",
                    "embedding_model": "unused-test-model",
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
        common.CONFIG_PATH = self.config_path
        common.ensure_schema()

    def tearDown(self):
        common.CONFIG_PATH = self.original_config_path
        self.temporary_directory.cleanup()

    def _create_reset_fixture(self):
        source = self.conversations / "private.conversation.json"
        source.write_text(
            json.dumps({"id": "private", "messages": [{"content": "private source"}]}),
            encoding="utf-8",
        )
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()

        generation_one = "1" * 32
        generation_two = "2" * 32
        temporary_token = "3" * 32
        targeted = {
            self.index_path,
            self.ids_path,
            self.manifest_path,
            self.index_dir / f"memory.{generation_one}.faiss",
            self.index_dir / f"memory.{generation_two}.faiss",
            self.index_dir / f"chunk_ids.{generation_one}.json",
            self.index_dir / f"chunk_ids.{generation_two}.json",
            self.index_dir
            / f".memory.{generation_one}.faiss.{temporary_token}.tmp",
            self.index_dir
            / f".chunk_ids.{generation_two}.json.{temporary_token}.tmp",
            self.index_dir / f".memory.manifest.json.{temporary_token}.tmp",
        }
        for artifact in targeted:
            artifact.write_bytes(f"private derived data: {artifact.name}".encode("utf-8"))

        wal_path = Path(str(self.db_path) + "-wal")
        shm_path = Path(str(self.db_path) + "-shm")
        wal_path.write_bytes(b"private wal data")
        shm_path.write_bytes(b"private shm data")
        targeted.update({wal_path, shm_path})

        unrelated = {
            self.index_dir / "unrelated.faiss": b"unrelated faiss",
            self.index_dir / "unrelated.json": b"unrelated json",
            self.index_dir / ".unrelated.tmp": b"unrelated temporary data",
            self.index_dir / "memory.not-a-generation.faiss": b"similar unrelated faiss",
            self.index_dir / "chunk_ids.not-a-generation.json": b"similar unrelated json",
        }
        for path, content in unrelated.items():
            path.write_bytes(content)

        return source, source_hash, targeted, unrelated

    def test_cli_reset_removes_all_recognized_derived_artifacts_and_preserves_neighbors(self):
        source, source_hash, targeted, unrelated = self._create_reset_fixture()

        with (
            mock.patch.object(builtins, "input", return_value="DELETE"),
            mock.patch.object(
                sys,
                "argv",
                [
                    "create_memory_matrix_db.py",
                    "--db",
                    str(self.db_path),
                    "--reset",
                ],
            ),
        ):
            create_memory_matrix_db.main()

        remaining_targets = sorted(
            str(path) for path in targeted if path.exists()
        )
        self.assertEqual(
            remaining_targets,
            [],
            "CLI reset retained recognized Memory Matrix derived artifacts",
        )
        self.assertTrue(self.db_path.exists(), "empty database was not recreated")
        with closing(sqlite3.connect(self.db_path)) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 0
            )
        for path, content in unrelated.items():
            with self.subTest(unrelated=path.name):
                self.assertEqual(path.read_bytes(), content)
        self.assertTrue(source.exists())
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), source_hash)

    def test_menu_and_cli_reset_delegate_to_the_same_canonical_implementation(self):
        calls = []

        def record_reset(cfg):
            calls.append(dict(cfg))
            return True

        with (
            mock.patch.object(builtins, "input", return_value="DELETE"),
            mock.patch.object(
                derived_reset, "reset_derived_memory", side_effect=record_reset
            ) as canonical_reset,
        ):
            self.assertTrue(memory_service.delete_memory())
            with mock.patch.object(
                sys,
                "argv",
                [
                    "create_memory_matrix_db.py",
                    "--db",
                    str(self.db_path),
                    "--reset",
                ],
            ):
                create_memory_matrix_db.main()

        self.assertEqual(canonical_reset.call_count, 2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(Path(calls[0]["db_path"]), self.db_path)
        self.assertEqual(Path(calls[1]["db_path"]), self.db_path)
        self.assertEqual(calls[0]["faiss_index_path"], calls[1]["faiss_index_path"])
        self.assertEqual(calls[0]["faiss_ids_path"], calls[1]["faiss_ids_path"])
        self.assertEqual(calls[0]["faiss_manifest_path"], calls[1]["faiss_manifest_path"])


if __name__ == "__main__":
    unittest.main()
