from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tests.test_sqlite_faiss_consistency_regression import common


class SchemaIsolationTest(unittest.TestCase):
    def test_schema_initialization_uses_temporary_database(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary_root = Path(temporary_directory)
            conversations = temporary_root / "conversations"
            conversations.mkdir()
            database = temporary_root / "data" / "memory.db"
            config_path = temporary_root / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "conversation_dir": str(conversations),
                        "db_path": str(database),
                        "faiss_index_path": str(
                            temporary_root / "index" / "memory.faiss"
                        ),
                        "faiss_ids_path": str(
                            temporary_root / "index" / "chunk_ids.json"
                        ),
                    }
                ),
                encoding="utf-8",
            )
            original_config_path = common.CONFIG_PATH
            common.CONFIG_PATH = config_path
            try:
                common.ensure_schema()
                connection = common.connect_db()
                try:
                    names = {
                        row[0]
                        for row in connection.execute(
                            "SELECT name FROM sqlite_master"
                        )
                    }
                finally:
                    connection.close()
            finally:
                common.CONFIG_PATH = original_config_path

            self.assertTrue(database.is_relative_to(temporary_root))
            self.assertTrue(
                {
                    "chunks",
                    "chunks_fts",
                    "chunks_ai",
                    "chunks_ad",
                    "chunks_au",
                }.issubset(names)
            )


if __name__ == "__main__":
    unittest.main()
