from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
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
)

import installed_app  # noqa: E402
import memory_service  # noqa: E402
import run_resident  # noqa: E402


class Rc5InstalledAcceptanceRegressionTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.temporary_directory.name)
        self.profile = self.temp / "C" / "Users" / "Test User"
        self.local_app_data = self.profile / "AppData" / "Local"
        self.app_dir = self.local_app_data / "Programs" / "Memory Matrix"
        (self.app_dir / "runtime").mkdir(parents=True)
        (self.app_dir / "scripts").mkdir()
        (self.app_dir / "runtime" / "python.exe").write_bytes(b"synthetic runtime")
        (self.app_dir / "scripts" / "mcp_server.py").write_text(
            "# synthetic installed server\n", encoding="utf-8"
        )
        self.config_path = self.local_app_data / "Memory Matrix" / "config.json"
        self.original_config_path = common.CONFIG_PATH
        self.original_embedding = common.embedding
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

    def tearDown(self):
        common.CONFIG_PATH = self.original_config_path
        common.embedding = self.original_embedding
        self.environment.stop()
        self.temporary_directory.cleanup()

    def _initialize(self) -> dict:
        conversations = self.profile / ".lmstudio" / "conversations"
        conversations.mkdir(parents=True, exist_ok=True)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(installed_app.initialize(self.app_dir, self.config_path), 0)
        common.CONFIG_PATH = self.config_path
        return common.load_config()

    def test_fresh_initialization_verifies_config_paths_source_and_mcp_sidecar(self):
        conversations = self.profile / ".lmstudio" / "conversations"
        conversations.mkdir(parents=True)
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(installed_app.initialize(self.app_dir, self.config_path), 0)

        cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
        sidecar = self.config_path.parent / "mcp-memory-matrix.json"
        self.assertTrue(Path(cfg["db_path"]).parent.is_dir())
        self.assertTrue(Path(cfg["faiss_index_path"]).parent.is_dir())
        self.assertTrue(sidecar.is_file())
        self.assertEqual(
            json.loads(sidecar.read_text(encoding="utf-8")),
            installed_app.installed_mcp_document(self.app_dir, self.config_path),
        )
        displayed = output.getvalue()
        self.assertIn("Installed initialization verification: PASS", displayed)
        self.assertIn(f"LM Studio conversations path: {conversations}", displayed)
        self.assertIn("Conversation files discovered: 0", displayed)

    def test_configuration_check_reports_source_count_timestamps_and_zero_warning(self):
        cfg = self._initialize()
        conversations = Path(cfg["conversation_dir"])
        first = conversations / "first.conversation.json"
        second = conversations / "second.conversation.json"
        _write_conversation(first, "first", "first synthetic conversation")
        _write_conversation(second, "second", "second synthetic conversation")
        os.utime(first, (1_700_000_000, 1_700_000_000))
        os.utime(second, (1_710_000_000, 1_710_000_000))

        output = io.StringIO()
        with (
            mock.patch.object(
                installed_app.requests,
                "post",
                side_effect=OSError("offline"),
                create=True,
            ),
            redirect_stdout(output),
        ):
            self.assertEqual(installed_app.check(self.app_dir, self.config_path), 0)
        displayed = output.getvalue()
        self.assertIn(f"LM Studio conversations path: {conversations}", displayed)
        self.assertIn("Conversation files discovered: 2", displayed)
        self.assertIn("Oldest source timestamp:", displayed)
        self.assertIn("Newest source timestamp:", displayed)

        first.unlink()
        second.unlink()
        connection = sqlite3.connect(cfg["db_path"])
        connection.execute(
            "INSERT INTO chunks(conversation_id,text,indexed_at) VALUES(?,?,?)",
            ("existing-derived", "existing derived row", "2026-01-01T00:00:00Z"),
        )
        connection.commit()
        connection.close()
        output = io.StringIO()
        with (
            mock.patch.object(
                installed_app.requests,
                "post",
                side_effect=OSError("offline"),
                create=True,
            ),
            redirect_stdout(output),
        ):
            self.assertEqual(installed_app.check(self.app_dir, self.config_path), 0)
        displayed = output.getvalue()
        self.assertIn("Conversation files discovered: 0", displayed)
        self.assertIn(
            "WARNING: No LM Studio conversation files were found at the configured path.",
            displayed,
        )
        self.assertIn("existing derived memory", displayed.lower())
        self.assertIn("source path may be incorrect", displayed.lower())

    def test_manual_reconcile_reports_scanned_changed_removed_failures_and_final_counts(self):
        cfg = self._initialize()
        source = Path(cfg["conversation_dir"]) / "one.conversation.json"
        _write_conversation(source, "one", "reconciliation summary anchor")
        common.embedding = _deterministic_embedding
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertTrue(memory_service.reconcile_once())
        displayed = output.getvalue()
        self.assertIn("Source files scanned: 1", displayed)
        self.assertIn("Ingested/updated: 1", displayed)
        self.assertIn("Removed/reconciled: 0", displayed)
        self.assertIn("Failures pending retry: 0", displayed)
        self.assertIn("Final indexed conversations: 1", displayed)
        self.assertIn("Final indexed chunks: 1", displayed)

    def test_second_normal_launch_routes_safely_to_maintenance(self):
        output = io.StringIO()
        with (
            mock.patch.object(run_resident, "maintenance_requested", return_value=False),
            mock.patch.object(run_resident.memory_service, "resident", return_value=False),
            mock.patch.object(run_resident.memory_service, "menu") as menu,
            redirect_stdout(output),
        ):
            self.assertEqual(run_resident.main(), 0)
        menu.assert_called_once_with()
        self.assertIn("already active", output.getvalue().lower())
        self.assertIn("maintenance", output.getvalue().lower())

    def test_inno_checks_post_install_initialization_result_and_preserves_appid(self):
        installer_path = ROOT / "packaging" / "MemoryMatrixSetup.iss"
        if not installer_path.is_file():
            self.skipTest("Inno Setup source is intentionally not installed")
        installer = installer_path.read_text(encoding="utf-8")
        self.assertIn('#define MyAppVersion "1.0.0-rc7"', installer)
        self.assertIn(
            '#define MyAppId "{E477CCB8-9E3D-4A6A-80AE-45A2D369BD38}"',
            installer,
        )
        self.assertIn("RunInstalledHelper('initialize', SW_HIDE)", installer)
        self.assertIn("InitializationResult <> 0", installer)
        self.assertIn("RaiseException", installer)


if __name__ == "__main__":
    unittest.main()
