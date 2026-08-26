from __future__ import annotations

import struct
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class Rc6PackagingRegressionTest(unittest.TestCase):
    def test_canonical_icon_is_multiresolution_and_bundled(self):
        icon = ROOT / "assets" / "Clean-Brain.ico"
        self.assertTrue(icon.is_file())
        payload = icon.read_bytes()
        reserved, kind, count = struct.unpack_from("<HHH", payload)
        self.assertEqual((reserved, kind), (0, 1))
        self.assertGreaterEqual(count, 6)
        sizes = set()
        for offset in range(6, 6 + (count * 16), 16):
            width, height = struct.unpack_from("<BB", payload, offset)
            sizes.add((256 if width == 0 else width, 256 if height == 0 else height))
        self.assertTrue({(16, 16), (32, 32), (48, 48), (256, 256)} <= sizes)

    def test_rc6_installer_uses_tray_pythonw_icon_and_stable_upgrade_identity(self):
        installer_path = ROOT / "packaging" / "MemoryMatrixSetup.iss"
        if not installer_path.is_file():
            self.skipTest("Inno Setup source is intentionally not installed")
        installer = installer_path.read_text(encoding="utf-8")
        self.assertIn('#define MyAppVersion "1.0.0-rc7"', installer)
        self.assertIn("#define MyAppUpgradeRank 1000007", installer)
        self.assertIn(
            '#define MyAppId "{E477CCB8-9E3D-4A6A-80AE-45A2D369BD38}"', installer
        )
        self.assertIn("UsePreviousAppDir=yes", installer)
        self.assertIn("SetupIconFile=..\\assets\\Clean-Brain.ico", installer)
        self.assertIn("UninstallDisplayIcon={app}\\assets\\Clean-Brain.ico", installer)
        self.assertIn(
            'Name: "{group}\\Memory Matrix"; Filename: "{app}\\runtime\\pythonw.exe"',
            installer,
        )
        self.assertIn("scripts\\tray_controller.py", installer)
        self.assertIn('IconFilename: "{app}\\assets\\Clean-Brain.ico"', installer)
        self.assertNotIn(
            'Name: "{group}\\Memory Matrix"; Filename: "{app}\\Memory Matrix.cmd"',
            installer,
        )

    def test_build_stages_assets_and_rc6_artifact_names(self):
        build_path = ROOT / "packaging" / "BUILD_STANDALONE_INSTALLER.ps1"
        if not build_path.is_file():
            self.skipTest("developer build scripts are intentionally not installed")
        build = build_path.read_text(encoding="utf-8")
        self.assertIn('"assets"', build)
        self.assertIn("MemoryMatrix-1.0.0-rc7-source.zip", build)

    def test_installed_documentation_describes_rc6_tray_lifecycle(self):
        guide = (ROOT / "docs" / "USER_GUIDE.md").read_text(encoding="utf-8")
        for text in (
            "brain icon appears in the Windows notification area",
            "Stop Resident",
            "Restart Resident",
            "Quit Memory Matrix",
            "Double-click the icon",
            "do not uninstall first",
            "Configure / Repair MCP",
            "timestamped byte-for-byte backup",
            "preferred LLM",
        ):
            with self.subTest(text=text):
                self.assertIn(text, guide)


if __name__ == "__main__":
    unittest.main()
