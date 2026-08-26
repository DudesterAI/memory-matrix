from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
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
import portable_self_test  # noqa: E402


ANCHOR = "rc5 synthetic lifecycle retrieval anchor"


class Rc5SyntheticInstalledLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.temporary_directory.name)
        self.profile = self.temp / "C" / "Users" / "Test User"
        self.local_app_data = self.profile / "AppData" / "Local"
        self.app_dir = self.local_app_data / "Programs" / "Memory Matrix"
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
        self._stage_program_files()

    def tearDown(self):
        common.CONFIG_PATH = self.original_config_path
        common.embedding = self.original_embedding
        self.environment.stop()
        self.temporary_directory.cleanup()

    def _stage_program_files(self):
        (self.app_dir / "runtime").mkdir(parents=True, exist_ok=True)
        (self.app_dir / "scripts").mkdir(exist_ok=True)
        (self.app_dir / "runtime" / "python.exe").write_bytes(b"private runtime")
        (self.app_dir / "scripts" / "mcp_server.py").write_text(
            "# staged production entry\n", encoding="utf-8"
        )

    def test_fresh_install_keep_reinstall_and_delete_lifecycle(self):
        conversations = self.profile / ".lmstudio" / "conversations"
        conversations.mkdir(parents=True)
        source = conversations / "lifecycle.conversation.json"
        _write_conversation(source, "lifecycle", ANCHOR)
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()

        initialization = io.StringIO()
        with redirect_stdout(initialization):
            self.assertEqual(installed_app.initialize(self.app_dir, self.config_path), 0)
        self.assertIn("Installed initialization verification: PASS", initialization.getvalue())
        common.CONFIG_PATH = self.config_path
        cfg = common.load_config()
        common.embedding = _deterministic_embedding

        check_output = io.StringIO()
        with (
            mock.patch.object(
                installed_app.requests,
                "post",
                side_effect=OSError("offline"),
                create=True,
            ),
            redirect_stdout(check_output),
        ):
            self.assertEqual(installed_app.check(self.app_dir, self.config_path), 0)
        self.assertIn("Conversation files discovered: 1", check_output.getvalue())
        sidecar = self.config_path.parent / "mcp-memory-matrix.json"
        self.assertEqual(
            json.loads(sidecar.read_text(encoding="utf-8")),
            installed_app.installed_mcp_document(self.app_dir, self.config_path),
        )

        resident_output = io.StringIO()
        with (
            mock.patch.object(memory_service.time, "sleep", side_effect=KeyboardInterrupt),
            redirect_stdout(resident_output),
        ):
            self.assertTrue(memory_service.resident(False))
        self.assertIn("Memory Matrix resident running", resident_output.getvalue())
        results = common.hybrid_search(ANCHOR, top_k=3)
        self.assertTrue(results)
        self.assertIn(ANCHOR, results[0]["text"])

        self_test_output = io.StringIO()
        with (
            mock.patch.object(portable_self_test, "STAGES", ()),
            redirect_stdout(self_test_output),
        ):
            self.assertEqual(portable_self_test.main(), 0)
        self.assertIn("SELF-TEST RESULT: PASS", self_test_output.getvalue())

        status_output = io.StringIO()
        with (
            mock.patch.object(
                memory_service.installed_app.requests,
                "post",
                side_effect=OSError("offline"),
                create=True,
            ),
            redirect_stdout(status_output),
        ):
            self.assertTrue(memory_service.status())
        self.assertIn("Conversation files discovered: 1", status_output.getvalue())
        self.assertIn("Indexed conversations: 1", status_output.getvalue())

        retained_config = self.config_path.read_bytes()
        shutil.rmtree(self.app_dir)
        self.assertTrue(self.config_path.is_file())
        self.assertTrue(Path(cfg["db_path"]).is_file())
        self._stage_program_files()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(installed_app.initialize(self.app_dir, self.config_path), 0)
        self.assertEqual(self.config_path.read_bytes(), retained_config)
        connection = sqlite3.connect(cfg["db_path"])
        try:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 1
            )
        finally:
            connection.close()
        self.assertTrue(common.hybrid_search(ANCHOR, top_k=3))

        decoy = Path(cfg["faiss_index_path"]).parent / "unrelated-neighbor.json"
        decoy.write_text("preserve", encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(installed_app.delete_user_data(self.config_path), 0)
        self.assertFalse(self.config_path.exists())
        self.assertFalse(Path(cfg["db_path"]).exists())
        self.assertEqual(decoy.read_text(encoding="utf-8"), "preserve")
        self.assertTrue(source.is_file())
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), source_hash)


if __name__ == "__main__":
    unittest.main()
