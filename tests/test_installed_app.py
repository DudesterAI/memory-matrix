from __future__ import annotations

import hashlib
import io
import json
import multiprocessing
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest import mock

from tests.test_sqlite_faiss_consistency_regression import (
    OLD_TEXT,
    _deterministic_embedding,
    _write_conversation,
    common,
    ingest,
)

import installed_app
from writer_lock import acquire_writer_lock, release_writer_lock


def _run_writer_check(config_path: str, result) -> None:
    result.put(installed_app.check_writer(Path(config_path)))


class InstalledApplicationRegressionTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.temporary_directory.name)
        self.app_dir = self.temp / "Program Files With Spaces" / "Memory Matrix"
        self.app_dir.mkdir(parents=True)
        (self.app_dir / "runtime").mkdir()
        (self.app_dir / "scripts").mkdir()
        (self.app_dir / "runtime" / "python.exe").write_bytes(b"synthetic runtime")
        (self.app_dir / "scripts" / "mcp_server.py").write_text(
            "# synthetic installed server\n", encoding="utf-8"
        )
        self.app_data = self.temp / "Local App Data" / "Memory Matrix"
        self.config_path = self.app_data / "config.json"
        self.profile = self.temp / "User Profile"
        self.profile.mkdir()
        self.environment = mock.patch.dict(
            "os.environ",
            {
                "LOCALAPPDATA": str(self.temp / "Local App Data"),
                "USERPROFILE": str(self.profile),
                "ProgramFiles": str(self.temp / "Program Files"),
            },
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

    def test_initialize_creates_external_config_and_preserves_it_on_upgrade(self):
        self.assertEqual(installed_app.initialize(self.app_dir, self.config_path), 0)
        document = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertTrue(Path(document["db_path"]).is_relative_to(self.app_data))
        self.assertTrue(Path(document["faiss_index_path"]).is_relative_to(self.app_data))
        self.assertFalse(self.config_path.is_relative_to(self.app_dir))
        self.assertTrue(Path(document["db_path"]).exists())

        document["upgrade_preservation_sentinel"] = "keep-me"
        self.config_path.write_text(json.dumps(document, indent=2), encoding="utf-8")
        preserved = self.config_path.read_bytes()
        self.assertEqual(installed_app.initialize(self.app_dir, self.config_path), 0)
        self.assertEqual(self.config_path.read_bytes(), preserved)

    def test_initialize_fails_verification_when_installed_mcp_server_is_missing(self):
        (self.app_dir / "scripts" / "mcp_server.py").unlink()
        with self.assertRaisesRegex(RuntimeError, "installed initialization is incomplete"):
            installed_app.initialize(self.app_dir, self.config_path)

    def test_mcp_helper_generates_snippet_without_modifying_existing_entries(self):
        lmstudio = self.profile / ".lmstudio"
        lmstudio.mkdir()
        existing = lmstudio / "mcp.json"
        existing.write_text(
            json.dumps({"mcpServers": {"unrelated": {"command": "keep.exe"}}}),
            encoding="utf-8",
        )
        original = existing.read_bytes()

        snippet = installed_app._write_mcp_snippet(self.app_dir, self.config_path)
        generated = json.loads(snippet.read_text(encoding="utf-8"))

        self.assertIn("memory-matrix", generated["mcpServers"])
        self.assertEqual(existing.read_bytes(), original)
        self.assertEqual(
            generated["mcpServers"]["memory-matrix"]["env"][
                "MEMORY_MATRIX_CONFIG_PATH"
            ],
            str(self.config_path),
        )

    def test_installed_mcp_entry_has_one_authoritative_complete_shape(self):
        entry = installed_app.installed_mcp_entry(self.app_dir, self.config_path)
        self.assertEqual(
            entry,
            {
                "command": str(self.app_dir / "runtime" / "python.exe"),
                "args": [str(self.app_dir / "scripts" / "mcp_server.py")],
                "cwd": str(self.app_dir),
                "env": {"MEMORY_MATRIX_CONFIG_PATH": str(self.config_path)},
            },
        )

    def test_authoritative_entry_preserves_real_world_d_drive_and_spaced_user_paths(self):
        app_dir = Path(r"D:\AI\Memory Matrix")
        config_path = Path(
            r"C:\Users\Test User\AppData\Local\Memory Matrix\config.json"
        )
        entry = installed_app.installed_mcp_entry(app_dir, config_path)
        self.assertEqual(entry["command"], r"D:\AI\Memory Matrix\runtime\python.exe")
        self.assertEqual(
            entry["args"], [r"D:\AI\Memory Matrix\scripts\mcp_server.py"]
        )
        self.assertEqual(entry["cwd"], r"D:\AI\Memory Matrix")
        self.assertEqual(
            entry["env"]["MEMORY_MATRIX_CONFIG_PATH"],
            r"C:\Users\Test User\AppData\Local\Memory Matrix\config.json",
        )

    def test_command_line_mcp_generator_uses_the_same_authoritative_entry(self):
        generated = subprocess.run(
            [
                sys.executable,
                str(Path(installed_app.__file__).parent / "generate_mcp_config.py"),
                "--app-dir",
                str(self.app_dir),
                "--config",
                str(self.config_path),
            ],
            cwd=self.temp,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(generated.returncode, 0, generated.stdout + generated.stderr)
        self.assertEqual(
            json.loads(generated.stdout)["mcpServers"]["memory-matrix"],
            installed_app.installed_mcp_entry(self.app_dir, self.config_path),
        )

    def test_configuration_check_rejects_each_obsolete_mcp_variant(self):
        installed_app.initialize(self.app_dir, self.config_path)
        mcp_dir = self.profile / ".lmstudio"
        mcp_dir.mkdir(exist_ok=True)
        mcp_path = mcp_dir / "mcp.json"
        expected = installed_app.installed_mcp_entry(self.app_dir, self.config_path)
        variants = {
            "old virtual environment command": {
                **expected,
                "command": str(self.app_dir / ".venv" / "Scripts" / "python.exe"),
            },
            "missing environment": {key: value for key, value in expected.items() if key != "env"},
            "wrong working directory": {**expected, "cwd": str(self.temp)},
            "wrong server script": {
                **expected,
                "args": [str(self.app_dir / "scripts" / "obsolete_server.py")],
            },
            "wrong bundled runtime": {
                **expected,
                "command": str(self.app_dir / "runtime" / "pythonw.exe"),
            },
            "wrong configuration path": {
                **expected,
                "env": {"MEMORY_MATRIX_CONFIG_PATH": str(self.app_dir / "config.json")},
            },
            "quoted configuration value": {
                **expected,
                "env": {"MEMORY_MATRIX_CONFIG_PATH": f'"{self.config_path}"'},
            },
            "malformed environment": {**expected, "env": ["not", "an", "object"]},
        }
        mcp_path.unlink(missing_ok=True)
        output = io.StringIO()
        with (
            mock.patch.object(
                installed_app.requests,
                "post",
                side_effect=OSError("offline test"),
                create=True,
            ),
            redirect_stdout(output),
        ):
            self.assertEqual(
                installed_app.check(self.app_dir, self.config_path, write_snippet=False),
                0,
            )
        self.assertIn("MCP configuration status: ABSENT", output.getvalue())

        for label, entry in variants.items():
            with self.subTest(label=label):
                mcp_path.write_text(
                    json.dumps({"mcpServers": {"memory-matrix": entry}}),
                    encoding="utf-8",
                )
                output = io.StringIO()
                with (
                    mock.patch.object(
                        installed_app.requests,
                        "post",
                        side_effect=OSError("offline test"),
                        create=True,
                    ),
                    redirect_stdout(output),
                ):
                    self.assertEqual(
                        installed_app.check(
                            self.app_dir, self.config_path, write_snippet=False
                        ),
                        0,
                    )
                displayed = output.getvalue()
                self.assertIn("MCP configuration status: INVALID", displayed)
                self.assertNotIn("MCP entry detected", displayed)

        mcp_path.write_text(
            json.dumps({"mcpServers": {"memory-matrix": expected}}),
            encoding="utf-8",
        )
        output = io.StringIO()
        with (
            mock.patch.object(
                installed_app.requests,
                "post",
                side_effect=OSError("offline test"),
                create=True,
            ),
            redirect_stdout(output),
        ):
            self.assertEqual(
                installed_app.check(self.app_dir, self.config_path, write_snippet=False),
                0,
            )
        self.assertIn("MCP configuration status: VALID", output.getvalue())

    def test_read_only_check_does_not_claim_that_a_snippet_was_written(self):
        installed_app.initialize(self.app_dir, self.config_path)
        snippet = self.config_path.parent / "mcp-memory-matrix.json"
        snippet.unlink()
        output = io.StringIO()
        with (
            mock.patch.object(
                installed_app.requests,
                "post",
                side_effect=OSError("offline test"),
                create=True,
            ),
            redirect_stdout(output),
        ):
            self.assertEqual(
                installed_app.check(self.app_dir, self.config_path, write_snippet=False),
                0,
            )
        self.assertFalse(snippet.exists())
        self.assertNotIn("MCP snippet:", output.getvalue())
        self.assertNotIn("MCP snippet written:", output.getvalue())
        self.assertIn("Expected MCP configuration:", output.getvalue())

    def test_standalone_check_atomically_writes_the_authoritative_snippet(self):
        installed_app.initialize(self.app_dir, self.config_path)
        snippet = self.config_path.parent / "mcp-memory-matrix.json"
        snippet.unlink()
        output = io.StringIO()
        with (
            mock.patch.object(
                installed_app.requests,
                "post",
                side_effect=OSError("offline test"),
                create=True,
            ),
            redirect_stdout(output),
        ):
            self.assertEqual(installed_app.check(self.app_dir, self.config_path), 0)
        self.assertTrue(snippet.is_file())
        self.assertEqual(
            json.loads(snippet.read_text(encoding="utf-8"))["mcpServers"][
                "memory-matrix"
            ],
            installed_app.installed_mcp_entry(self.app_dir, self.config_path),
        )
        self.assertIn(f"MCP snippet written: {snippet}", output.getvalue())

    def test_uninstall_delete_uses_canonical_reset_and_preserves_sources_and_decoys(self):
        installed_app.initialize(self.app_dir, self.config_path)
        common.CONFIG_PATH = self.config_path
        cfg = common.load_config()
        conversations = Path(cfg["conversation_dir"])
        conversations.mkdir(parents=True)
        source = conversations / "private.conversation.json"
        _write_conversation(source, "private", OLD_TEXT)
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        ingest.ingest_file(source, rebuild=True)

        index_dir = Path(cfg["faiss_index_path"]).parent
        decoys = {
            index_dir / "unrelated.faiss": b"unrelated faiss",
            index_dir / "unrelated.json": b"unrelated json",
            index_dir / ".unrelated.tmp": b"unrelated temporary",
        }
        for path, content in decoys.items():
            path.write_bytes(content)

        self.assertEqual(installed_app.delete_user_data(self.config_path), 0)

        self.assertFalse(self.config_path.exists())
        self.assertFalse(Path(cfg["db_path"]).exists())
        self.assertFalse(Path(cfg["faiss_manifest_path"]).exists())
        self.assertFalse(any(index_dir.glob("memory.*.faiss")))
        self.assertFalse(any(index_dir.glob("chunk_ids.*.json")))
        for path, content in decoys.items():
            with self.subTest(decoy=path.name):
                self.assertEqual(path.read_bytes(), content)
        self.assertTrue(source.exists())
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), source_hash)

    def test_writer_check_rejects_ownership_and_recovers_after_release(self):
        installed_app.initialize(self.app_dir, self.config_path)
        common.CONFIG_PATH = self.config_path
        database = common.load_config()["db_path"]
        ownership = acquire_writer_lock(database)
        self.assertIsNotNone(ownership)
        try:
            context = multiprocessing.get_context("spawn")
            result = context.Queue()
            process = context.Process(
                target=_run_writer_check, args=(str(self.config_path), result)
            )
            process.start()
            process.join(15)
            self.assertFalse(process.is_alive())
            self.assertEqual(process.exitcode, 0)
            self.assertEqual(result.get(timeout=2), 2)
        finally:
            release_writer_lock(ownership)
        self.assertEqual(installed_app.check_writer(self.config_path), 0)

    def test_uninstall_holds_writer_ownership_through_configuration_deletion(self):
        installed_app.initialize(self.app_dir, self.config_path)
        observed = []

        def observe_outer_ownership(_cfg, recreate=False):
            self.assertFalse(recreate)
            context = multiprocessing.get_context("spawn")
            result = context.Queue()
            process = context.Process(
                target=_run_writer_check, args=(str(self.config_path), result)
            )
            process.start()
            process.join(15)
            self.assertFalse(process.is_alive())
            self.assertEqual(process.exitcode, 0)
            observed.append(result.get(timeout=2))
            return True

        with mock.patch.object(
            installed_app.derived_reset,
            "reset_derived_memory",
            side_effect=observe_outer_ownership,
        ):
            self.assertEqual(installed_app.delete_user_data(self.config_path), 0)

        self.assertEqual(observed, [2])
        self.assertFalse(self.config_path.exists())


if __name__ == "__main__":
    unittest.main()
