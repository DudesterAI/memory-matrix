from __future__ import annotations

import json
import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ACCEPTANCE_SOURCE = ROOT / "packaging" / "rc6_interactive_acceptance.py"
if ACCEPTANCE_SOURCE.is_file():
    spec = importlib.util.spec_from_file_location(
        "rc6_interactive_acceptance", ACCEPTANCE_SOURCE
    )
    acceptance = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(acceptance)
else:
    acceptance = None


class Rc6InteractiveAcceptanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if acceptance is None:
            raise unittest.SkipTest(
                "interactive acceptance packager is intentionally source-only"
            )

    def test_self_contained_acceptance_executable_stages_the_exact_payload(self):
        installer = (ROOT / "packaging" / "RC6InteractiveAcceptance.iss").read_text(
            encoding="utf-8"
        )
        self.assertIn("Uninstallable=no", installer)
        self.assertIn("PrivilegesRequired=lowest", installer)
        self.assertIn(
            "OutputBaseFilename=MemoryMatrix-1.0.0-rc6-Interactive-Acceptance",
            installer,
        )
        self.assertIn(
            'Source: "staging\\app\\*"; DestDir: "{app}\\packaging\\staging\\app"',
            installer,
        )
        self.assertIn(
            'Filename: "{app}\\packaging\\staging\\app\\runtime\\pythonw.exe"',
            installer,
        )
        self.assertIn('--root ""{app}""', installer)
        self.assertIn(
            '--result ""{userdesktop}\\RC6-INTERACTIVE-ACCEPTANCE-RESULT.txt""',
            installer,
        )
        self.assertNotIn(".lmstudio", installer.lower())
        self.assertNotIn("Memory Matrix\\config.json", installer)

    def test_double_click_launcher_uses_staged_pythonw_with_quoted_root(self):
        launcher_path = ROOT / "Run Memory Matrix RC6 Interactive Acceptance.cmd"
        launcher_bytes = launcher_path.read_bytes()
        self.assertNotIn(b"\n", launcher_bytes.replace(b"\r\n", b""))
        launcher = launcher_bytes.decode("utf-8")
        self.assertIn(
            'set "RC6_ROOT=%RC6_ROOT:~0,-1%"', launcher
        )
        self.assertIn(
            'set "RC6_PYTHONW=%RC6_ROOT%\\packaging\\staging\\app\\runtime\\pythonw.exe"',
            launcher,
        )
        self.assertIn('"%RC6_TEST%" --root "%RC6_ROOT%"', launcher)
        self.assertNotIn("%LOCALAPPDATA%", launcher)
        self.assertNotIn("%USERPROFILE%\\.lmstudio", launcher)

    def test_session_uses_only_synthetic_absolute_paths_and_exact_argv(self):
        with tempfile.TemporaryDirectory(prefix="RC6 Test User Path ") as folder:
            session = Path(folder) / "Memory Matrix Interactive State"
            paths = acceptance.prepare_session(ROOT, session)
            config = json.loads(paths["config"].read_text(encoding="utf-8"))
            session_resolved = session.resolve()
            for key in (
                "conversation_dir",
                "db_path",
                "faiss_index_path",
                "faiss_ids_path",
                "faiss_manifest_path",
            ):
                self.assertTrue(Path(config[key]).is_relative_to(session_resolved))
            self.assertEqual(list(paths["source"].iterdir()), [])
            self.assertEqual(config["lmstudio_embeddings_url"], "http://127.0.0.1:9/v1/embeddings")

            command = acceptance.tray_command(paths)
            self.assertEqual(command[0], str(paths["pythonw"]))
            self.assertEqual(command[1], str(paths["controller"]))
            self.assertEqual(command[command.index("--config") + 1], str(paths["config"]))
            self.assertEqual(paths["app_dir"], ROOT / "packaging" / "staging" / "app")
            self.assertEqual(command[command.index("--app-dir") + 1], str(paths["app_dir"]))
            self.assertEqual(command[command.index("--icon") + 1], str(paths["icon"]))
            self.assertEqual(
                command[command.index("--resident-worker") + 1], str(paths["worker"])
            )
            self.assertNotIn(str(Path.home() / ".lmstudio"), " ".join(command))

            self.assertTrue(
                (paths["app_dir"] / "scripts" / "interactive_action.py").is_file()
            )

    def test_manual_packet_requires_visible_feedback_for_every_tray_action(self):
        source = ACCEPTANCE_SOURCE.read_text(encoding="utf-8")
        for required in (
            "Double-click opens a visible Status / Configuration Check window.",
            "Status / Configuration Check stays visible until acknowledged.",
            "Ingest / Reconcile opens visibly and keeps its result readable.",
            "Run Self-Test visibly reports PASS/FAIL and waits for acknowledgement.",
            "Maintenance opens a visible, interactive maintenance menu.",
            "Quit Memory Matrix removes the tray icon.",
        ):
            with self.subTest(required=required):
                self.assertIn(required, source)


if __name__ == "__main__":
    unittest.main()
