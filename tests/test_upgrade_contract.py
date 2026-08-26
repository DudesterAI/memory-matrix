from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tests.test_sqlite_faiss_consistency_regression import (  # noqa: E402
    _deterministic_embedding,
    _write_conversation,
    common,
    ingest,
)

import installed_app  # noqa: E402


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class UpgradeContractRegressionTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.temporary_directory.name)
        self.profile = self.temp / "C" / "Users" / "Test User"
        self.local_app_data = self.profile / "AppData" / "Local"
        self.app_dir = self.temp / "D Drive" / "Custom Apps" / "Memory Matrix"
        self.config_path = self.local_app_data / "Memory Matrix" / "config.json"
        (self.app_dir / "runtime").mkdir(parents=True)
        (self.app_dir / "scripts").mkdir()
        (self.app_dir / "runtime" / "python.exe").write_bytes(b"synthetic runtime vN")
        (self.app_dir / "scripts" / "mcp_server.py").write_text(
            "# synthetic application version N\n", encoding="utf-8"
        )
        self.environment = mock.patch.dict(
            os.environ,
            {
                "LOCALAPPDATA": str(self.local_app_data),
                "USERPROFILE": str(self.profile),
                "ProgramFiles": str(self.temp / "Program Files"),
            },
            clear=False,
        )
        self.environment.start()
        self.original_config_path = common.CONFIG_PATH
        self.original_embedding = common.embedding
        common.embedding = _deterministic_embedding

    def tearDown(self):
        common.CONFIG_PATH = self.original_config_path
        common.embedding = self.original_embedding
        self.environment.stop()
        self.temporary_directory.cleanup()

    def _custom_configuration(self) -> dict:
        persistent = self.temp / "User Chosen Persistent State" / "Memory Matrix"
        return {
            "conversation_dir": str(
                self.temp / "User Chosen LM Studio Store" / "conversations"
            ),
            "db_path": str(persistent / "sqlite" / "chosen-memory.sqlite3"),
            "faiss_index_path": str(persistent / "semantic" / "chosen.faiss"),
            "faiss_ids_path": str(persistent / "semantic" / "chosen-ids.json"),
            "faiss_manifest_path": str(
                persistent / "semantic" / "chosen-manifest.json"
            ),
            "lmstudio_embeddings_url": "http://127.0.0.1:4321/custom/embeddings",
            "embedding_model": "user-selected-embedding-model",
            "poll_seconds": 37,
            "chunk_chars": 2222,
            "chunk_overlap": 111,
            "hybrid_semantic_weight": 0.61,
            "hybrid_keyword_weight": 0.39,
            "default_top_k": 13,
            "user_extension": {
                "enabled": True,
                "path": str(self.temp / "User Extension Path With Spaces"),
            },
        }

    def _write_custom_configuration(self) -> tuple[dict, bytes]:
        document = self._custom_configuration()
        self.config_path.parent.mkdir(parents=True)
        serialized = (json.dumps(document, indent=4) + "\n").encode("utf-8")
        self.config_path.write_bytes(serialized)
        Path(document["conversation_dir"]).mkdir(parents=True)
        return document, serialized

    def test_upgrade_preserves_every_existing_configuration_value_and_bytes(self):
        document, original_bytes = self._write_custom_configuration()
        changed_future_defaults = {
            key: f"new-default-for-{key}" for key in document
        }

        with (
            mock.patch.object(
                installed_app,
                "_default_config",
                return_value=changed_future_defaults,
            ) as defaults,
            redirect_stdout(StringIO()),
        ):
            self.assertEqual(
                installed_app.initialize(self.app_dir, self.config_path), 0
            )

        defaults.assert_not_called()
        self.assertEqual(self.config_path.read_bytes(), original_bytes)
        self.assertEqual(
            json.loads(self.config_path.read_text(encoding="utf-8")), document
        )

    def test_in_place_upgrade_preserves_derived_state_and_custom_paths(self):
        document, original_config = self._write_custom_configuration()
        with redirect_stdout(StringIO()):
            self.assertEqual(
                installed_app.initialize(self.app_dir, self.config_path), 0
            )

        common.CONFIG_PATH = self.config_path
        source = Path(document["conversation_dir"]) / "upgrade.conversation.json"
        _write_conversation(source, "upgrade-contract", "upgrade preservation anchor")
        self.assertTrue(ingest.ingest_file(source, rebuild=True))

        database = Path(document["db_path"])
        manifest = Path(document["faiss_manifest_path"])
        manifest_document = json.loads(manifest.read_text(encoding="utf-8"))
        index = manifest.parent / manifest_document["index_file"]
        identifiers = manifest.parent / manifest_document["ids_file"]
        semantic_hashes = {
            manifest: _sha256(manifest),
            index: _sha256(index),
            identifiers: _sha256(identifiers),
        }
        mcp_sidecar = self.config_path.parent / "mcp-memory-matrix.json"
        original_mcp_bytes = mcp_sidecar.read_bytes()
        connection = sqlite3.connect(database)
        try:
            generation = connection.execute(
                "SELECT value FROM memory_meta WHERE key='memory_generation'"
            ).fetchone()[0]
            rows = connection.execute(
                "SELECT conversation_id, text, source_path FROM chunks ORDER BY id"
            ).fetchall()
            source_rows = connection.execute(
                "SELECT source_path, source_mtime_ns, source_size FROM source_files"
            ).fetchall()
        finally:
            connection.close()

        # Simulate RC6 replacing only installer-owned application files over RC5.
        (self.app_dir / "scripts" / "mcp_server.py").write_text(
            "# synthetic application version RC6\n", encoding="utf-8"
        )
        for name in ("tray_controller.py", "tray_ipc.py", "resident_worker.py"):
            shutil.copy2(ROOT / "scripts" / name, self.app_dir / "scripts" / name)
        (self.app_dir / "assets").mkdir()
        shutil.copy2(
            ROOT / "assets" / "Clean-Brain.ico",
            self.app_dir / "assets" / "Clean-Brain.ico",
        )
        with (
            mock.patch.object(
                installed_app,
                "_default_config",
                side_effect=AssertionError("upgrade consulted fresh-install defaults"),
            ),
            redirect_stdout(StringIO()),
        ):
            self.assertEqual(
                installed_app.initialize(self.app_dir, self.config_path), 0
            )

        self.assertEqual(self.config_path.read_bytes(), original_config)
        self.assertEqual(json.loads(self.config_path.read_text("utf-8")), document)
        self.assertEqual(mcp_sidecar.read_bytes(), original_mcp_bytes)
        self.assertTrue((self.app_dir / "scripts" / "tray_controller.py").is_file())
        self.assertTrue((self.app_dir / "assets" / "Clean-Brain.ico").is_file())
        for path, expected_hash in semantic_hashes.items():
            with self.subTest(artifact=path.name):
                self.assertEqual(_sha256(path), expected_hash)

        connection = sqlite3.connect(database)
        try:
            self.assertEqual(
                connection.execute(
                    "SELECT value FROM memory_meta WHERE key='memory_generation'"
                ).fetchone()[0],
                generation,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT conversation_id, text, source_path FROM chunks ORDER BY id"
                ).fetchall(),
                rows,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT source_path, source_mtime_ns, source_size FROM source_files"
                ).fetchall(),
                source_rows,
            )
        finally:
            connection.close()
        results = common.hybrid_search("upgrade preservation anchor", top_k=3)
        self.assertTrue(results)
        self.assertIn("upgrade preservation anchor", results[0]["text"])

    def test_installer_source_preserves_identity_location_and_blocks_newer_rank(self):
        installer_path = ROOT / "packaging" / "MemoryMatrixSetup.iss"
        if not installer_path.is_file():
            self.skipTest("Inno Setup source is intentionally not installed")
        installer = installer_path.read_text(encoding="utf-8")
        self.assertIn(
            '#define MyAppId "{E477CCB8-9E3D-4A6A-80AE-45A2D369BD38}"',
            installer,
        )
        self.assertIn("UsePreviousAppDir=yes", installer)
        self.assertIn("MyAppUpgradeRank", installer)
        self.assertIn("RegQueryDWordValue", installer)
        self.assertIn("InstalledRank > {#MyAppUpgradeRank}", installer)
        self.assertIn("function InitializeSetup(): Boolean", installer)


if __name__ == "__main__":
    unittest.main()
