from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

PROBE = """\
import json
import os
import sys

with open(os.environ["MEMORY_MATRIX_ARGV_CAPTURE"], "w", encoding="utf-8") as handle:
    json.dump(sys.argv, handle)
with open(os.environ["MEMORY_MATRIX_ENV_CAPTURE"], "w", encoding="utf-8") as handle:
    json.dump({"config": os.environ.get("MEMORY_MATRIX_CONFIG_PATH")}, handle)
"""


def _stage_isolated_runtime(destination: Path) -> Path:
    """Copy the minimal launcher runtime without junctions or other reparse points."""
    base_executable = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
    runtime_home = base_executable.parent
    destination.mkdir(parents=True)
    candidates = {base_executable}
    for pattern in ("python*.dll", "python*.zip", "vcruntime*.dll"):
        candidates.update(path for path in runtime_home.glob(pattern) if path.is_file())
    for source in sorted(candidates, key=lambda path: path.name.casefold()):
        shutil.copy2(source, destination / source.name)
    if not (destination / "python.exe").is_file():
        raise RuntimeError(f"isolated Python launcher was not staged from {runtime_home}")
    return runtime_home


class InstalledLauncherQuotingRegressionTest(unittest.TestCase):
    def setUp(self):
        self.maxDiff = None
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.temporary_directory.name)
        self.profile = self.temp / "C" / "Users" / "Test User"
        self.local_app_data = self.profile / "AppData" / "Local"
        self.app_dir = (
            self.local_app_data / "Programs" / "Memory Matrix"
        )
        self.scripts = self.app_dir / "scripts"
        self.scripts.mkdir(parents=True)
        self.capture = self.temp / "argv.json"
        self.environment_capture = self.temp / "environment.json"

        for filename in (
            "Memory Matrix.cmd",
            "Memory Matrix Maintenance.cmd",
            "Memory Matrix Configuration Check.cmd",
            "Memory Matrix Self-Test.cmd",
            "SELF_TEST_MEMORY_MATRIX.bat",
        ):
            shutil.copy2(ROOT / filename, self.app_dir / filename)

        for filename in (
            "generate_mcp_config.py",
            "installed_app.py",
            "memory_service.py",
            "portable_self_test.py",
            "run_resident.py",
        ):
            (self.scripts / filename).write_text(PROBE, encoding="utf-8")

        self.runtime_dir = self.app_dir / "runtime"
        self.runtime_home = _stage_isolated_runtime(self.runtime_dir)

    def tearDown(self):
        self.temporary_directory.cleanup()

    def _run_launcher(self, filename: str) -> list[str]:
        self.capture.unlink(missing_ok=True)
        self.environment_capture.unlink(missing_ok=True)
        environment = os.environ.copy()
        environment.pop("MEMORY_MATRIX_CONFIG_PATH", None)
        environment.update(
            {
                "LOCALAPPDATA": str(self.local_app_data),
                "USERPROFILE": str(self.profile),
                "MEMORY_MATRIX_ARGV_CAPTURE": str(self.capture),
                "MEMORY_MATRIX_ENV_CAPTURE": str(self.environment_capture),
                "PYTHONHOME": str(self.runtime_home),
            }
        )
        environment.pop("PYTHONPATH", None)
        completed = subprocess.run(
            [
                environment.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
                "/d",
                "/c",
                str(self.app_dir / filename),
            ],
            cwd=self.temp,
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(
            completed.returncode,
            0,
            f"{filename} failed:\nSTDOUT:\n{completed.stdout}\nSTDERR:\n{completed.stderr}",
        )
        self.assertTrue(
            self.capture.is_file(),
            f"{filename} did not invoke its intended Python entry point",
        )
        return json.loads(self.capture.read_text(encoding="utf-8"))

    def _captured_config(self):
        return json.loads(self.environment_capture.read_text(encoding="utf-8"))[
            "config"
        ]

    def _run_direct_helper(self, script: str, arguments: list[str]) -> list[str]:
        self.capture.unlink(missing_ok=True)
        self.environment_capture.unlink(missing_ok=True)
        environment = os.environ.copy()
        environment.update(
            {
                "MEMORY_MATRIX_ARGV_CAPTURE": str(self.capture),
                "MEMORY_MATRIX_ENV_CAPTURE": str(self.environment_capture),
                "PYTHONHOME": str(self.runtime_home),
            }
        )
        environment.pop("PYTHONPATH", None)
        completed = subprocess.run(
            [
                str(self.runtime_dir / "python.exe"),
                str(self.scripts / script),
                *arguments,
            ],
            cwd=self.temp,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        return json.loads(self.capture.read_text(encoding="utf-8"))

    def test_synthetic_installed_runtime_is_not_a_reparse_point(self):
        attributes = os.lstat(self.runtime_dir).st_file_attributes
        self.assertFalse(
            attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT,
            "portable launcher testing must not depend on a junction, symlink, "
            "or other reparse point that Windows can classify as an untrusted mount",
        )

    def test_configuration_check_preserves_each_argument_with_spaced_paths(self):
        argv = self._run_launcher("Memory Matrix Configuration Check.cmd")
        self.assertEqual(
            argv,
            [
                str(self.scripts / "installed_app.py"),
                "--app-dir",
                str(self.app_dir),
                "--config",
                str(self.local_app_data / "Memory Matrix" / "config.json"),
                "check",
            ],
            "the real launcher did not preserve --app-dir, --config, and check as "
            "separate argv elements",
        )
        self.assertEqual(
            self._captured_config(),
            str(self.local_app_data / "Memory Matrix" / "config.json"),
        )

    def test_other_installed_launchers_accept_spaced_install_paths(self):
        expectations = {
            "Memory Matrix.cmd": self.scripts / "run_resident.py",
            "Memory Matrix Maintenance.cmd": self.scripts / "memory_service.py",
            "Memory Matrix Self-Test.cmd": self.scripts / "portable_self_test.py",
        }
        for launcher, script in expectations.items():
            with self.subTest(launcher=launcher):
                self.assertEqual(self._run_launcher(launcher), [str(script)])
                expected_config = (
                    None
                    if launcher == "Memory Matrix Self-Test.cmd"
                    else str(self.local_app_data / "Memory Matrix" / "config.json")
                )
                self.assertEqual(self._captured_config(), expected_config)

    def test_inno_shortcuts_and_helpers_use_direct_quoted_invocation(self):
        installer_path = ROOT / "packaging" / "MemoryMatrixSetup.iss"
        if not installer_path.is_file():
            self.skipTest("Inno Setup source is intentionally not installed")
        installer = installer_path.read_text(encoding="utf-8")
        self.assertIn(
            '#define MyAppId "{E477CCB8-9E3D-4A6A-80AE-45A2D369BD38}"',
            installer,
        )
        self.assertIn('#define MyAppVersion "1.0.0-rc7"', installer)
        self.assertIn("RunInstalledHelper('initialize', SW_HIDE)", installer)
        self.assertIn("InitializationResult <> 0", installer)
        self.assertIn("RaiseException", installer)
        self.assertIn(
            "AppPath := RemoveBackslashUnlessRoot(ExpandConstant('{app}'));",
            installer,
        )
        self.assertIn(
            "Exec(ExpandConstant('{app}\\runtime\\python.exe'), Parameters, ''",
            installer,
        )
        self.assertNotIn("cmd.exe", installer.lower())
        self.assertIn(
            'Name: "{group}\\Memory Matrix"; Filename: "{app}\\runtime\\pythonw.exe"',
            installer,
        )
        self.assertIn("scripts\\tray_controller.py", installer)
        for target in (
            "Memory Matrix Maintenance.cmd",
            "Memory Matrix Configuration Check.cmd",
            "Memory Matrix Self-Test.cmd",
            "README.md",
        ):
            self.assertIn(f'Filename: "{{app}}\\{target}"', installer)

    def test_post_install_mcp_and_uninstall_helpers_receive_exact_spaced_argv(self):
        common_arguments = [
            "--app-dir",
            str(self.app_dir),
            "--config",
            str(self.local_app_data / "Memory Matrix" / "config.json"),
        ]
        for command in (
            "initialize",
            "check-writer",
            "stop-tray",
            "delete-user-data",
        ):
            with self.subTest(command=command):
                self.assertEqual(
                    self._run_direct_helper(
                        "installed_app.py", [*common_arguments, command]
                    ),
                    [
                        str(self.scripts / "installed_app.py"),
                        *common_arguments,
                        command,
                    ],
                )
        self.assertEqual(
            self._run_direct_helper("generate_mcp_config.py", common_arguments),
            [str(self.scripts / "generate_mcp_config.py"), *common_arguments],
        )

        installer_path = ROOT / "packaging" / "MemoryMatrixSetup.iss"
        if installer_path.is_file():
            installer = installer_path.read_text(encoding="utf-8")
            self.assertIn("Choice = IDCANCEL", installer)
            self.assertIn("Choice = IDYES", installer)
            self.assertIn("delete-user-data", installer)
            self.assertIn("Result := True", installer)

    def test_real_launchers_also_work_from_an_isolated_custom_drive_style_path(self):
        original_app_dir = self.app_dir
        original_scripts = self.scripts
        original_runtime = self.runtime_dir
        alternate_app = self.temp / "D Drive Replica" / "AI" / "Memory Matrix"
        alternate_scripts = alternate_app / "scripts"
        alternate_scripts.mkdir(parents=True)
        for filename in (
            "Memory Matrix.cmd",
            "Memory Matrix Maintenance.cmd",
            "Memory Matrix Configuration Check.cmd",
            "Memory Matrix Self-Test.cmd",
            "SELF_TEST_MEMORY_MATRIX.bat",
        ):
            shutil.copy2(ROOT / filename, alternate_app / filename)
        for filename in (
            "installed_app.py",
            "memory_service.py",
            "portable_self_test.py",
            "run_resident.py",
        ):
            (alternate_scripts / filename).write_text(PROBE, encoding="utf-8")
        alternate_runtime = alternate_app / "runtime"
        _stage_isolated_runtime(alternate_runtime)
        try:
            self.app_dir = alternate_app
            self.scripts = alternate_scripts
            self.runtime_dir = alternate_runtime
            argv = self._run_launcher("Memory Matrix Configuration Check.cmd")
            self.assertEqual(argv[2], str(alternate_app))
            self.assertEqual(argv[-1], "check")
            self.assertEqual(
                self._run_launcher("Memory Matrix.cmd"),
                [str(alternate_scripts / "run_resident.py")],
            )
        finally:
            self.app_dir = original_app_dir
            self.scripts = original_scripts
            self.runtime_dir = original_runtime


if __name__ == "__main__":
    unittest.main()
