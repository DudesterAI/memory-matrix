from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from contextlib import closing, redirect_stdout


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import installed_mcp  # noqa: E402
from tests.test_sqlite_faiss_consistency_regression import common  # noqa: E402
import installed_app  # noqa: E402
import interactive_action  # noqa: E402
import tray_controller  # noqa: E402


class Rc7McpConfigurationRegressionTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.temporary_directory.name)
        self.profile = self.temp / "C" / "Users" / "Test User Unicode-Ω"
        self.lmstudio = self.profile / ".lmstudio"
        self.lmstudio.mkdir(parents=True)
        self.mcp_path = self.lmstudio / "mcp.json"
        self.app_dir = self.temp / "D Drive" / "Programs" / "Memory Matrix"
        self.config_path = (
            self.profile / "AppData" / "Local" / "Memory Matrix" / "config.json"
        )
        (self.app_dir / "runtime").mkdir(parents=True)
        (self.app_dir / "scripts").mkdir()
        (self.app_dir / "runtime" / "python.exe").write_bytes(b"runtime")
        (self.app_dir / "scripts" / "mcp_server.py").write_text(
            "# server\n", encoding="utf-8"
        )
        self.config_path.parent.mkdir(parents=True)
        self.config_path.write_text("{}", encoding="utf-8")

    def tearDown(self):
        self.temporary_directory.cleanup()

    def _inspect(self):
        return installed_mcp.inspect_mcp_configuration(
            self.mcp_path,
            self.app_dir,
            self.config_path,
            expected_user_dir=self.lmstudio,
        )

    def _repair(self, **kwargs):
        return installed_mcp.configure_or_repair_mcp(
            self.mcp_path,
            self.app_dir,
            self.config_path,
            expected_user_dir=self.lmstudio,
            confirm=lambda _message: True,
            **kwargs,
        )

    def _write(self, document):
        self.mcp_path.write_text(
            json.dumps(document, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def test_status_matrix_distinguishes_absent_missing_entry_stale_valid_and_malformed(self):
        self.assertEqual(self._inspect().state, installed_mcp.McpState.FILE_ABSENT)

        self._write({})
        self.assertEqual(
            self._inspect().state, installed_mcp.McpState.NEEDS_CONFIGURATION
        )

        self._write({"mcpServers": {"unrelated": {"command": "keep.exe"}}})
        self.assertEqual(
            self._inspect().state, installed_mcp.McpState.NEEDS_CONFIGURATION
        )

        expected = installed_mcp.installed_mcp_entry(
            self.app_dir, self.config_path
        )
        variants = {
            "wrong command": {**expected, "command": "wrong.exe"},
            "wrong args": {**expected, "args": ["wrong.py"]},
            "wrong cwd": {**expected, "cwd": str(self.temp)},
            "missing env": {k: v for k, v in expected.items() if k != "env"},
            "wrong config": {
                **expected,
                "env": {"MEMORY_MATRIX_CONFIG_PATH": str(self.temp / "wrong.json")},
            },
        }
        for label, entry in variants.items():
            with self.subTest(label=label):
                self._write({"mcpServers": {"memory-matrix": entry}})
                self.assertEqual(
                    self._inspect().state, installed_mcp.McpState.NEEDS_REPAIR
                )

        self._write({"mcpServers": {"memory-matrix": expected}})
        self.assertEqual(self._inspect().state, installed_mcp.McpState.CONFIGURED)

        self.mcp_path.write_bytes(b'{"mcpServers": broken')
        malformed = self._inspect()
        self.assertEqual(malformed.state, installed_mcp.McpState.FILE_INVALID)
        self.assertTrue(malformed.problems)

    def test_missing_lm_studio_user_directory_is_not_created(self):
        missing = self.temp / "Missing Profile" / ".lmstudio"
        result = installed_mcp.ensure_fresh_install_mcp(
            missing / "mcp.json",
            self.app_dir,
            self.config_path,
            expected_user_dir=missing,
        )
        self.assertEqual(result.state, installed_mcp.McpState.USER_DATA_NOT_FOUND)
        self.assertFalse(missing.exists())

    def test_fresh_install_creates_canonical_file_only_when_absent(self):
        result = installed_mcp.ensure_fresh_install_mcp(
            self.mcp_path,
            self.app_dir,
            self.config_path,
            expected_user_dir=self.lmstudio,
        )
        self.assertTrue(result.changed)
        self.assertEqual(self._inspect().state, installed_mcp.McpState.CONFIGURED)
        document = json.loads(self.mcp_path.read_text(encoding="utf-8"))
        self.assertEqual(
            document,
            installed_mcp.installed_mcp_document(self.app_dir, self.config_path),
        )
        self.assertEqual(installed_mcp.backup_paths(self.mcp_path), [])

    def test_fresh_install_does_not_silently_change_existing_shared_file(self):
        original = {
            "schemaVersion": 7,
            "mcpServers": {"unrelated": {"command": "keep.exe", "unknown": 42}},
        }
        self._write(original)
        before = self.mcp_path.read_bytes()
        result = installed_mcp.ensure_fresh_install_mcp(
            self.mcp_path,
            self.app_dir,
            self.config_path,
            expected_user_dir=self.lmstudio,
        )
        self.assertFalse(result.changed)
        self.assertEqual(result.state, installed_mcp.McpState.NEEDS_CONFIGURATION)
        self.assertEqual(self.mcp_path.read_bytes(), before)
        self.assertEqual(installed_mcp.backup_paths(self.mcp_path), [])

    def test_explicit_repair_merges_only_memory_matrix_and_creates_exact_backup(self):
        original = {
            "schemaVersion": 9,
            "unknownTop": {"preserve": True},
            "mcpServers": {
                "alpha": {"command": "alpha.exe", "env": {"A": "B"}},
                "beta": {"command": "beta.exe", "unknown": [1, 2, 3]},
            },
        }
        self._write(original)
        before = self.mcp_path.read_bytes()
        result = self._repair()
        self.assertTrue(result.changed)
        self.assertIsNotNone(result.backup_path)
        self.assertEqual(result.backup_path.read_bytes(), before)
        repaired = json.loads(self.mcp_path.read_text(encoding="utf-8"))
        self.assertEqual(repaired["schemaVersion"], 9)
        self.assertEqual(repaired["unknownTop"], original["unknownTop"])
        self.assertEqual(repaired["mcpServers"]["alpha"], original["mcpServers"]["alpha"])
        self.assertEqual(repaired["mcpServers"]["beta"], original["mcpServers"]["beta"])
        self.assertEqual(self._inspect().state, installed_mcp.McpState.CONFIGURED)

    def test_stale_entry_repair_preserves_unknown_compatible_entry_fields(self):
        stale = {
            "command": "old.exe",
            "args": ["old.py"],
            "cwd": "old",
            "env": {"MEMORY_MATRIX_CONFIG_PATH": "old", "KEEP_ENV": "yes"},
            "disabled": False,
            "userNote": "preserve me",
        }
        self._write({"mcpServers": {"memory-matrix": stale}})
        self._repair()
        entry = json.loads(self.mcp_path.read_text("utf-8"))["mcpServers"][
            "memory-matrix"
        ]
        expected = installed_mcp.installed_mcp_entry(self.app_dir, self.config_path)
        self.assertEqual(entry["command"], expected["command"])
        self.assertEqual(entry["args"], expected["args"])
        self.assertEqual(entry["cwd"], expected["cwd"])
        self.assertEqual(entry["env"]["MEMORY_MATRIX_CONFIG_PATH"], expected["env"]["MEMORY_MATRIX_CONFIG_PATH"])
        self.assertEqual(entry["env"]["KEEP_ENV"], "yes")
        self.assertFalse(entry["disabled"])
        self.assertEqual(entry["userNote"], "preserve me")

    def test_existing_file_requires_explicit_confirmation(self):
        self._write({})
        before = self.mcp_path.read_bytes()
        result = installed_mcp.configure_or_repair_mcp(
            self.mcp_path,
            self.app_dir,
            self.config_path,
            expected_user_dir=self.lmstudio,
            confirm=lambda _message: False,
        )
        self.assertFalse(result.changed)
        self.assertTrue(result.cancelled)
        self.assertEqual(self.mcp_path.read_bytes(), before)
        self.assertEqual(installed_mcp.backup_paths(self.mcp_path), [])

    def test_valid_configuration_is_byte_preserved_without_backup(self):
        expected = installed_mcp.installed_mcp_entry(self.app_dir, self.config_path)
        self._write({"unknown": "keep", "mcpServers": {"memory-matrix": expected}})
        before = self.mcp_path.read_bytes()
        result = self._repair()
        self.assertFalse(result.changed)
        self.assertIn("already valid", result.message.lower())
        self.assertEqual(self.mcp_path.read_bytes(), before)
        self.assertEqual(installed_mcp.backup_paths(self.mcp_path), [])

    def test_repair_is_idempotent_and_does_not_duplicate_or_backup_noop(self):
        self._write({"mcpServers": {"unrelated": {"command": "keep"}}})
        first = self._repair()
        first_bytes = self.mcp_path.read_bytes()
        backups = installed_mcp.backup_paths(self.mcp_path)
        second = self._repair()
        self.assertTrue(first.changed)
        self.assertFalse(second.changed)
        self.assertEqual(self.mcp_path.read_bytes(), first_bytes)
        self.assertEqual(installed_mcp.backup_paths(self.mcp_path), backups)
        self.assertEqual(
            list(json.loads(first_bytes)["mcpServers"]).count("memory-matrix"), 1
        )

    def test_malformed_file_is_preserved_and_repair_refuses_to_guess(self):
        original = b'\xef\xbb\xbf{"mcpServers": invalid shared bytes'
        self.mcp_path.write_bytes(original)
        with self.assertRaises(installed_mcp.McpConfigurationError):
            self._repair()
        self.assertEqual(self.mcp_path.read_bytes(), original)
        self.assertEqual(installed_mcp.backup_paths(self.mcp_path), [])

    def test_non_object_or_non_object_servers_are_invalid_and_preserved(self):
        for document in ([], {"mcpServers": []}, {"mcpServers": "bad"}):
            with self.subTest(document=document):
                self._write(document)
                before = self.mcp_path.read_bytes()
                self.assertEqual(self._inspect().state, installed_mcp.McpState.FILE_INVALID)
                with self.assertRaises(installed_mcp.McpConfigurationError):
                    self._repair()
                self.assertEqual(self.mcp_path.read_bytes(), before)

    def test_post_write_validation_failure_rolls_back_byte_for_byte(self):
        self._write({"mcpServers": {"unrelated": {"command": "keep"}}})
        original = self.mcp_path.read_bytes()
        with self.assertRaisesRegex(
            installed_mcp.McpConfigurationError, "Previous MCP configuration restored"
        ):
            self._repair(post_validate=lambda _inspection: False)
        self.assertEqual(self.mcp_path.read_bytes(), original)
        self.assertEqual(hashlib.sha256(self.mcp_path.read_bytes()).digest(), hashlib.sha256(original).digest())
        self.assertEqual(len(installed_mcp.backup_paths(self.mcp_path)), 1)

    def test_concurrent_change_is_detected_before_publication(self):
        self._write({"mcpServers": {"unrelated": {"command": "original"}}})
        concurrent = b'{"mcpServers":{"concurrent":{"command":"wins"}}}\n'

        def change_file():
            self.mcp_path.write_bytes(concurrent)

        with self.assertRaisesRegex(installed_mcp.McpConfigurationError, "changed"):
            self._repair(before_publish=change_file)
        self.assertEqual(self.mcp_path.read_bytes(), concurrent)

    def test_write_and_permission_failures_leave_original_unchanged(self):
        self._write({})
        original = self.mcp_path.read_bytes()
        with mock.patch.object(
            installed_mcp, "_atomic_write_document", side_effect=PermissionError("denied")
        ):
            with self.assertRaises(PermissionError):
                self._repair()
        self.assertEqual(self.mcp_path.read_bytes(), original)

        self.mcp_path.unlink()
        with mock.patch.object(
            installed_mcp, "_atomic_create_document", side_effect=PermissionError("denied")
        ):
            with self.assertRaises(PermissionError):
                self._repair()
        self.assertFalse(self.mcp_path.exists())

    def test_target_must_be_exact_expected_user_owned_mcp_path(self):
        outside = self.temp / "neighbor" / "mcp.json"
        outside.parent.mkdir()
        with self.assertRaises(installed_mcp.McpConfigurationError):
            installed_mcp.configure_or_repair_mcp(
                outside,
                self.app_dir,
                self.config_path,
                expected_user_dir=self.lmstudio,
                confirm=lambda _message: True,
            )
        self.assertFalse(outside.exists())

    def test_restore_previous_configuration_is_confirmed_validated_and_reversible(self):
        original = {
            "unknown": "original",
            "mcpServers": {"unrelated": {"command": "keep.exe"}},
        }
        self._write(original)
        original_bytes = self.mcp_path.read_bytes()
        repaired = self._repair()
        repaired_bytes = self.mcp_path.read_bytes()
        self.assertNotEqual(repaired_bytes, original_bytes)

        cancelled = installed_mcp.restore_previous_mcp_configuration(
            self.mcp_path,
            expected_user_dir=self.lmstudio,
            confirm=lambda _message: False,
        )
        self.assertTrue(cancelled.cancelled)
        self.assertEqual(self.mcp_path.read_bytes(), repaired_bytes)

        restored = installed_mcp.restore_previous_mcp_configuration(
            self.mcp_path,
            expected_user_dir=self.lmstudio,
            confirm=lambda _message: True,
            backup_path=repaired.backup_path,
        )
        self.assertTrue(restored.changed)
        self.assertEqual(self.mcp_path.read_bytes(), original_bytes)
        self.assertIsNotNone(restored.backup_path)
        self.assertEqual(restored.backup_path.read_bytes(), repaired_bytes)

    def test_latest_restore_skips_invalid_backup(self):
        self._write({"mcpServers": {"unrelated": {"command": "original"}}})
        repaired = self._repair()
        invalid = self.mcp_path.with_name(
            self.mcp_path.name + ".memory-matrix-backup-99999999-999999"
        )
        invalid.write_bytes(b"not json")
        selected = installed_mcp.latest_valid_backup(self.mcp_path)
        self.assertEqual(selected, repaired.backup_path)

    def test_configure_and_restore_never_touch_source_conversations(self):
        conversations = self.lmstudio / "conversations"
        conversations.mkdir()
        source = conversations / "private.conversation.json"
        source.write_bytes(b'{"private":"source conversation"}')
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        self._write({"mcpServers": {"unrelated": {"command": "keep"}}})
        repaired = self._repair()
        installed_mcp.restore_previous_mcp_configuration(
            self.mcp_path,
            expected_user_dir=self.lmstudio,
            confirm=lambda _message: True,
            backup_path=repaired.backup_path,
        )
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), source_hash)


class Rc7InstalledOnboardingRegressionTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.temporary_directory.name)
        self.profile = self.temp / "C" / "Users" / "Ordinary User"
        self.local = self.profile / "AppData" / "Local"
        self.lmstudio = self.profile / ".lmstudio"
        (self.lmstudio / "conversations").mkdir(parents=True)
        self.app_dir = self.temp / "Custom Install With Spaces" / "Memory Matrix"
        (self.app_dir / "runtime").mkdir(parents=True)
        (self.app_dir / "scripts").mkdir()
        (self.app_dir / "runtime" / "python.exe").write_bytes(b"runtime")
        (self.app_dir / "scripts" / "mcp_server.py").write_text(
            "# server\n", encoding="utf-8"
        )
        (self.app_dir / "scripts" / "installed_app.py").write_text(
            "# installed helper\n", encoding="utf-8"
        )
        (self.app_dir / "scripts" / "interactive_action.py").write_text(
            "# runner\n", encoding="utf-8"
        )
        self.config_path = self.local / "Memory Matrix" / "config.json"
        self.mcp_path = self.lmstudio / "mcp.json"
        self.environment = mock.patch.dict(
            os.environ,
            {
                "USERPROFILE": str(self.profile),
                "LOCALAPPDATA": str(self.local),
                "ProgramFiles": str(self.temp / "Program Files"),
            },
            clear=False,
        )
        self.environment.start()
        self.original_config = common.CONFIG_PATH

    def tearDown(self):
        common.CONFIG_PATH = self.original_config
        self.environment.stop()
        self.temporary_directory.cleanup()

    def _initialize(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(
                installed_app.initialize(self.app_dir, self.config_path), 0
            )

    def test_fresh_installer_initialization_creates_and_reports_shared_mcp(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(
                installed_app.initialize(self.app_dir, self.config_path), 0
            )
        self.assertTrue(self.mcp_path.is_file())
        self.assertEqual(
            installed_mcp.inspect_mcp_configuration(
                self.mcp_path,
                self.app_dir,
                self.config_path,
                expected_user_dir=self.lmstudio,
            ).state,
            installed_mcp.McpState.CONFIGURED,
        )
        self.assertIn("Memory Matrix MCP: CONFIGURED", output.getvalue())

        checked = io.StringIO()
        with (
            mock.patch.object(
                installed_app.requests,
                "post",
                side_effect=OSError("offline"),
                create=True,
            ),
            redirect_stdout(checked),
        ):
            self.assertEqual(installed_app.check(self.app_dir, self.config_path), 0)
        displayed = checked.getvalue()
        self.assertIn(f"LM Studio MCP file: {self.mcp_path}", displayed)
        self.assertIn("Memory Matrix MCP: CONFIGURED", displayed)

    def test_upgrade_preserves_valid_shared_mcp_config_and_derived_bytes(self):
        self._initialize()
        config = json.loads(self.config_path.read_text("utf-8"))
        config["unknownUpgradeField"] = {"preserve": "exactly"}
        self.config_path.write_bytes(
            (json.dumps(config, indent=4, ensure_ascii=False) + "\n").encode("utf-8")
        )
        config_bytes = self.config_path.read_bytes()
        mcp = json.loads(self.mcp_path.read_text("utf-8"))
        mcp["unknownTop"] = {"keep": True}
        mcp["mcpServers"]["unrelated"] = {
            "command": "keep.exe",
            "unknown": [1, 2, 3],
        }
        self.mcp_path.write_bytes(
            (json.dumps(mcp, indent=3) + "\n").encode("utf-8")
        )
        mcp_bytes = self.mcp_path.read_bytes()
        database = Path(config["db_path"])
        with closing(sqlite3.connect(database)) as connection:
            derived_state = (
                connection.execute(
                    "SELECT value FROM memory_meta WHERE key='memory_generation'"
                ).fetchone()[0],
                connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
                connection.execute("SELECT COUNT(*) FROM source_files").fetchone()[0],
            )

        self._initialize()

        self.assertEqual(self.config_path.read_bytes(), config_bytes)
        self.assertEqual(self.mcp_path.read_bytes(), mcp_bytes)
        with closing(sqlite3.connect(database)) as connection:
            self.assertEqual(
                (
                    connection.execute(
                        "SELECT value FROM memory_meta WHERE key='memory_generation'"
                    ).fetchone()[0],
                    connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
                    connection.execute("SELECT COUNT(*) FROM source_files").fetchone()[0],
                ),
                derived_state,
            )

    def test_stale_upgrade_is_read_only_until_visible_explicit_repair(self):
        self._initialize()
        document = json.loads(self.mcp_path.read_text("utf-8"))
        document["unknownTop"] = "keep"
        document["mcpServers"]["unrelated"] = {"command": "keep.exe"}
        document["mcpServers"]["memory-matrix"]["command"] = "stale.exe"
        self.mcp_path.write_bytes((json.dumps(document, indent=2) + "\n").encode())
        stale_bytes = self.mcp_path.read_bytes()

        self._initialize()
        self.assertEqual(self.mcp_path.read_bytes(), stale_bytes)

        output = io.StringIO()
        with (
            mock.patch("builtins.input", return_value="YES"),
            redirect_stdout(output),
        ):
            self.assertEqual(
                installed_app.configure_mcp_interactive(
                    self.app_dir, self.config_path
                ),
                0,
            )
        repaired = json.loads(self.mcp_path.read_text("utf-8"))
        self.assertEqual(repaired["unknownTop"], "keep")
        self.assertEqual(
            repaired["mcpServers"]["unrelated"], {"command": "keep.exe"}
        )
        backups = installed_mcp.backup_paths(self.mcp_path)
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), stale_bytes)
        self.assertIn("Backup created:", output.getvalue())

    def test_malformed_shared_file_is_actionable_but_never_changed(self):
        self._initialize()
        malformed = b'{"mcpServers": broken shared configuration'
        self.mcp_path.write_bytes(malformed)
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(
                installed_app.configure_mcp_interactive(
                    self.app_dir, self.config_path
                ),
                2,
            )
        self.assertEqual(self.mcp_path.read_bytes(), malformed)
        self.assertEqual(installed_mcp.backup_paths(self.mcp_path), [])
        self.assertIn("will not overwrite", output.getvalue())

    def test_tray_status_and_visible_configure_action_use_production_helper(self):
        self._initialize()
        status = tray_controller.read_status(self.config_path, self.app_dir)
        self.assertEqual(status.mcp_status, "Configured")
        command = tray_controller.interactive_action_command(
            self.app_dir, self.config_path, "configure-mcp"
        )
        self.assertEqual(command[-1], "configure-mcp")
        self.assertEqual(command[0], str((self.app_dir / "runtime" / "python.exe").resolve()))
        self.assertEqual(
            interactive_action.action_command(
                self.app_dir, self.config_path, "configure-mcp"
            ),
            [
                str(self.app_dir / "runtime" / "python.exe"),
                "-u",
                str(self.app_dir / "scripts" / "installed_app.py"),
                "--app-dir",
                str(self.app_dir),
                "--config",
                str(self.config_path),
                "configure-mcp",
            ],
        )


if __name__ == "__main__":
    unittest.main()
