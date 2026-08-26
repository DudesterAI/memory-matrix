from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import interactive_action  # noqa: E402


class Rc6InteractiveActionRegressionTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.temporary_directory.name)
        self.app_dir = self.temp / "Programs" / "Memory Matrix"
        self.config_path = (
            self.temp
            / "Users"
            / "Test User"
            / "AppData"
            / "Local"
            / "Memory Matrix"
            / "config.json"
        )
        (self.app_dir / "runtime").mkdir(parents=True)
        (self.app_dir / "scripts").mkdir(parents=True)
        self.config_path.parent.mkdir(parents=True)
        (self.app_dir / "runtime" / "python.exe").write_bytes(b"synthetic runtime")
        for name in ("installed_app.py", "memory_service.py", "portable_self_test.py"):
            (self.app_dir / "scripts" / name).write_text(
                "# synthetic production script\n", encoding="utf-8"
            )
        self.config_path.write_text("{}", encoding="utf-8")

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_each_action_delegates_to_the_existing_production_script_with_exact_argv(self):
        python = str(self.app_dir / "runtime" / "python.exe")
        scripts = self.app_dir / "scripts"
        expected = {
            "status": [
                python,
                "-u",
                str(scripts / "installed_app.py"),
                "--app-dir",
                str(self.app_dir),
                "--config",
                str(self.config_path),
                "check",
            ],
            "reconcile": [python, "-u", str(scripts / "memory_service.py"), "reconcile"],
            "self-test": [python, "-u", str(scripts / "portable_self_test.py")],
            "maintenance": [python, "-u", str(scripts / "memory_service.py")],
            "configure-mcp": [
                python,
                "-u",
                str(scripts / "installed_app.py"),
                "--app-dir",
                str(self.app_dir),
                "--config",
                str(self.config_path),
                "configure-mcp",
            ],
        }
        for action, command in expected.items():
            with self.subTest(action=action):
                self.assertEqual(
                    interactive_action.action_command(
                        self.app_dir, self.config_path, action
                    ),
                    command,
                )

    def test_every_completed_action_waits_for_user_acknowledgement(self):
        for action in (
            "status",
            "reconcile",
            "self-test",
            "maintenance",
            "configure-mcp",
        ):
            with self.subTest(action=action):
                completed = subprocess.CompletedProcess([], 0)
                with (
                    mock.patch.object(
                        interactive_action.subprocess, "run", return_value=completed
                    ) as run,
                    mock.patch.object(
                        interactive_action, "wait_for_acknowledgement"
                    ) as wait,
                    mock.patch.object(interactive_action, "_set_console_title"),
                ):
                    result = interactive_action.run_action(
                        self.app_dir, self.config_path, action
                    )
                self.assertEqual(result, 0)
                wait.assert_called_once_with()
                command = interactive_action.action_command(
                    self.app_dir, self.config_path, action
                )
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0], command)
                self.assertEqual(run.call_args.kwargs["cwd"], self.app_dir)
                self.assertEqual(
                    run.call_args.kwargs["env"]["MEMORY_MATRIX_CONFIG_PATH"],
                    str(self.config_path),
                )
                self.assertFalse(run.call_args.kwargs["check"])

    def test_failed_action_is_visible_and_still_waits_for_acknowledgement(self):
        completed = subprocess.CompletedProcess([], 7)
        with (
            mock.patch.object(
                interactive_action.subprocess, "run", return_value=completed
            ),
            mock.patch.object(
                interactive_action, "wait_for_acknowledgement"
            ) as wait,
            mock.patch.object(interactive_action, "_set_console_title"),
        ):
            result = interactive_action.run_action(
                self.app_dir, self.config_path, "reconcile"
            )
        self.assertEqual(result, 7)
        wait.assert_called_once_with()

    def test_no_pause_environment_is_available_for_automated_execution(self):
        with (
            mock.patch.dict(os.environ, {"MEMORY_MATRIX_NO_PAUSE": "1"}),
            mock.patch("builtins.input") as user_input,
        ):
            interactive_action.wait_for_acknowledgement()
        user_input.assert_not_called()


if __name__ == "__main__":
    unittest.main()
