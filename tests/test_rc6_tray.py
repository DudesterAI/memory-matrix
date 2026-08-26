from __future__ import annotations

import ctypes
import hashlib
import json
import multiprocessing
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tests.test_sqlite_faiss_consistency_regression import common  # noqa: E402
import tray_controller  # noqa: E402
import tray_ipc  # noqa: E402


def _hold_tray_lock(config_path: str, entered, release) -> None:
    ownership = tray_ipc.acquire_tray_lock(Path(config_path))
    entered.put(ownership is not None)
    if ownership is None:
        return
    release.wait(15)
    tray_ipc.release_tray_lock(ownership)


def _visible_windows_for(process_ids: set[int]) -> list[str]:
    if os.name != "nt":
        return []
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    titles: list[str] = []
    callback_type = ctypes.WINFUNCTYPE(
        ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p
    )

    @callback_type
    def visit(hwnd, _lparam):
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in process_ids and user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, len(buffer))
            titles.append(buffer.value or "<untitled visible window>")
        return True

    user32.EnumWindows(visit, 0)
    return titles


def _interactive_desktop_identity() -> str:
    if os.name != "nt":
        return "non-Windows"
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentThreadId.restype = ctypes.c_ulong
    user32.GetProcessWindowStation.restype = ctypes.c_void_p
    user32.GetThreadDesktop.argtypes = (ctypes.c_ulong,)
    user32.GetThreadDesktop.restype = ctypes.c_void_p

    def name(handle) -> str:
        needed = ctypes.c_ulong()
        user32.GetUserObjectInformationW(handle, 2, None, 0, ctypes.byref(needed))
        if not needed.value:
            return "unknown"
        buffer = ctypes.create_unicode_buffer(
            needed.value // ctypes.sizeof(ctypes.c_wchar)
        )
        if not user32.GetUserObjectInformationW(
            handle, 2, buffer, needed.value, ctypes.byref(needed)
        ):
            return "unknown"
        return buffer.value

    station = name(user32.GetProcessWindowStation())
    desktop = name(user32.GetThreadDesktop(kernel32.GetCurrentThreadId()))
    return f"{station}\\{desktop}"


class Rc6TrayRegressionTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.temporary_directory.name)
        self.profile = self.temp / "C" / "Users" / "Test User"
        self.profile.mkdir(parents=True)
        self.environment = mock.patch.dict(
            os.environ, {"USERPROFILE": str(self.profile)}, clear=False
        )
        self.environment.start()
        self.conversations = self.temp / "Custom Conversation Store"
        self.conversations.mkdir(parents=True)
        self.data_dir = self.temp / "Custom Derived State" / "data"
        self.index_dir = self.temp / "Custom Derived State" / "index"
        self.config_path = self.temp / "User Configuration" / "config.json"
        self.config_path.parent.mkdir(parents=True)
        self.config = {
            "conversation_dir": str(self.conversations),
            "db_path": str(self.data_dir / "memory.db"),
            "faiss_index_path": str(self.index_dir / "memory.faiss"),
            "faiss_ids_path": str(self.index_dir / "chunk_ids.json"),
            "faiss_manifest_path": str(self.index_dir / "memory.manifest.json"),
            "lmstudio_embeddings_url": "http://127.0.0.1:1/unused",
            "embedding_model": "tray-test-model",
            "poll_seconds": 1,
            "chunk_chars": 1800,
            "chunk_overlap": 200,
            "hybrid_semantic_weight": 0.7,
            "hybrid_keyword_weight": 0.3,
            "default_top_k": 8,
        }
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        self.original_config = common.CONFIG_PATH

    def tearDown(self):
        try:
            tray_ipc.request_tray_stop(self.config_path, wait_seconds=5)
        except Exception:
            pass
        common.CONFIG_PATH = self.original_config
        self.environment.stop()
        self.temporary_directory.cleanup()

    def test_missing_database_status_is_read_only(self):
        before = {
            path.relative_to(self.temp): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in self.temp.rglob("*")
            if path.is_file()
        }
        status = tray_controller.read_status(self.config_path)
        self.assertEqual(status.db_path, Path(self.config["db_path"]))
        self.assertFalse(status.db_exists)
        self.assertEqual(status.db_size_text, "Not yet created")
        self.assertEqual(status.conversation_count, 0)
        self.assertEqual(status.chunk_count, 0)
        self.assertEqual(status.semantic_status, "not built")
        self.assertFalse(Path(self.config["db_path"]).exists())
        after = {
            path.relative_to(self.temp): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in self.temp.rglob("*")
            if path.is_file()
        }
        self.assertEqual(after, before)

    def test_status_reports_database_counts_generation_and_semantic_state(self):
        common.CONFIG_PATH = self.config_path
        common.ensure_schema()
        connection = sqlite3.connect(self.config["db_path"])
        try:
            connection.execute(
                "INSERT INTO chunks(conversation_id,text,source_path) VALUES(?,?,?)",
                ("conversation-one", "first", str(self.conversations / "one.json")),
            )
            connection.execute(
                "INSERT INTO chunks(conversation_id,text,source_path) VALUES(?,?,?)",
                ("conversation-one", "second", str(self.conversations / "one.json")),
            )
            connection.execute(
                "INSERT INTO source_files(source_path,indexed_at) VALUES(?,?)",
                (str(self.conversations / "one.json"), "now"),
            )
            generation = connection.execute(
                "SELECT value FROM memory_meta WHERE key='memory_generation'"
            ).fetchone()[0]
            connection.commit()
        finally:
            connection.close()
        self.index_dir.mkdir(parents=True, exist_ok=True)
        (self.index_dir / f"memory.{generation}.faiss").write_bytes(b"index")
        (self.index_dir / f"chunk_ids.{generation}.json").write_text(
            json.dumps({"ids": [1, 2]}), encoding="utf-8"
        )
        Path(self.config["faiss_manifest_path"]).write_text(
            json.dumps(
                {
                    "format_version": 1,
                    "generation": generation,
                    "index_file": f"memory.{generation}.faiss",
                    "ids_file": f"chunk_ids.{generation}.json",
                    "vector_count": 2,
                    "dimension": 768,
                }
            ),
            encoding="utf-8",
        )

        status = tray_controller.read_status(self.config_path)
        self.assertTrue(status.db_exists)
        self.assertEqual(status.db_size_bytes, Path(self.config["db_path"]).stat().st_size)
        self.assertRegex(status.db_size_text, r"^[0-9.]+ (bytes|KB|MB|GB)$")
        self.assertEqual(status.conversation_count, 1)
        self.assertEqual(status.source_count, 1)
        self.assertEqual(status.chunk_count, 2)
        self.assertEqual(status.memory_generation, generation)
        self.assertEqual(status.semantic_status, "current (2 vectors)")

    @unittest.skipUnless(os.name == "nt", "Windows cross-process locking")
    def test_tray_singleton_is_cross_process_and_reacquirable(self):
        context = multiprocessing.get_context("spawn")
        entered = context.Queue()
        release = context.Event()
        process = context.Process(
            target=_hold_tray_lock,
            args=(str(self.config_path), entered, release),
        )
        process.start()
        self.assertTrue(entered.get(timeout=10))
        self.assertTrue(tray_ipc.tray_lock_is_owned(self.config_path))
        self.assertIsNone(tray_ipc.acquire_tray_lock(self.config_path))
        release.set()
        process.join(15)
        self.assertEqual(process.exitcode, 0)
        ownership = tray_ipc.acquire_tray_lock(self.config_path)
        self.assertIsNotNone(ownership)
        tray_ipc.release_tray_lock(ownership)

    @unittest.skipUnless(os.name == "nt", "Windows resident process lifecycle")
    def test_hidden_resident_start_duplicate_detection_stop_and_restart(self):
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        if not pythonw.is_file():
            self.skipTest("pythonw.exe is unavailable")
        worker_harness = self.temp / "resident-worker-harness.py"
        worker_harness.write_text(
            "import runpy,sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
            "from tests.test_sqlite_faiss_consistency_regression import common\n"
            f"runpy.run_path({str(SCRIPTS / 'resident_worker.py')!r}, run_name='__main__')\n",
            encoding="utf-8",
        )
        manager = tray_controller.ResidentManager(
            ROOT,
            self.config_path,
            python_executable=pythonw,
            worker_script=worker_harness,
        )
        self.assertTrue(manager.start(timeout=15))
        first_pid = manager.managed_pid
        status = tray_controller.read_status(self.config_path)
        self.assertTrue(status.db_exists)
        self.assertEqual(status.db_path, Path(self.config["db_path"]))
        self.assertEqual(status.conversation_count, 0)
        self.assertEqual(status.chunk_count, 0)
        self.assertTrue(manager.running)
        self.assertIsNotNone(first_pid)
        self.assertTrue(manager.running)
        self.assertEqual(_visible_windows_for({first_pid}), [])

        duplicate = tray_controller.ResidentManager(
            ROOT,
            self.config_path,
            python_executable=pythonw,
            worker_script=worker_harness,
        )
        self.assertFalse(duplicate.start(timeout=3))
        self.assertIsNone(duplicate.managed_pid)
        duplicate.close()

        self.assertTrue(manager.stop(timeout=15))
        self.assertFalse(manager.running)
        self.assertTrue(manager.restart(timeout=15))
        self.assertNotEqual(manager.managed_pid, first_pid)
        self.assertTrue(manager.stop(timeout=15))

    def test_tray_action_targets_are_explicit_and_space_safe(self):
        app_dir = self.temp / "Program Files With Spaces" / "Memory Matrix"
        expected = {
            "status": [str(app_dir / "Memory Matrix Configuration Check.cmd")],
            "reconcile": [str(app_dir / "Memory Matrix Maintenance.cmd"), "reconcile"],
            "maintenance": [str(app_dir / "Memory Matrix Maintenance.cmd")],
            "self-test": [str(app_dir / "Memory Matrix Self-Test.cmd")],
        }
        for action, command in expected.items():
            with self.subTest(action=action):
                self.assertEqual(tray_controller.action_command(app_dir, action), command)

        for action in expected:
            with self.subTest(interactive_action=action):
                interactive = tray_controller.interactive_action_command(
                    app_dir, self.config_path, action
                )
                self.assertEqual(
                    interactive,
                    [
                        str((app_dir / "runtime" / "python.exe").resolve(strict=False)),
                        str(
                            (app_dir / "scripts" / "interactive_action.py").resolve(
                                strict=False
                            )
                        ),
                        "--app-dir",
                        str(app_dir.resolve(strict=False)),
                        "--config",
                        str(self.config_path.resolve(strict=False)),
                        action,
                    ],
                )

    @unittest.skipUnless(os.name == "nt", "Windows interactive console launch")
    def test_tray_interactive_action_uses_a_visible_persistent_console_runner(self):
        app_dir = self.temp / "Program Files With Spaces" / "Memory Matrix"
        runtime = app_dir / "runtime" / "python.exe"
        runner = app_dir / "scripts" / "interactive_action.py"
        runtime.parent.mkdir(parents=True)
        runner.parent.mkdir(parents=True)
        runtime.write_bytes(b"synthetic executable")
        runner.write_text("# synthetic runner\n", encoding="utf-8")

        application = tray_controller.TrayApplication(
            app_dir,
            self.config_path,
            ROOT / "assets" / "Clean-Brain.ico",
            resident_python=Path(sys.executable).with_name("pythonw.exe"),
        )
        try:
            with (
                mock.patch.object(subprocess, "Popen") as popen,
                mock.patch.object(application, "_message_box") as message_box,
            ):
                application._launch_action("status")

            message_box.assert_not_called()
            popen.assert_called_once()
            command = popen.call_args.args[0]
            options = popen.call_args.kwargs
            self.assertEqual(
                command,
                [
                    str(runtime.resolve(strict=False)),
                    str(runner.resolve(strict=False)),
                    "--app-dir",
                    str(app_dir.resolve(strict=False)),
                    "--config",
                    str(self.config_path.resolve(strict=False)),
                    "status",
                ],
            )
            self.assertEqual(options["cwd"], app_dir.resolve(strict=False))
            self.assertEqual(options["creationflags"], tray_controller.CREATE_NEW_CONSOLE)
            self.assertNotEqual(options["creationflags"], tray_controller.CREATE_NO_WINDOW)
            self.assertEqual(
                options["env"]["MEMORY_MATRIX_CONFIG_PATH"],
                str(self.config_path.resolve(strict=False)),
            )
            self.assertNotIn("shell", options)
        finally:
            application.manager.close()
            application.tray_stop_event.close()

    @unittest.skipUnless(os.name == "nt", "Windows tray actions")
    def test_data_folder_action_uses_isolated_config_parent(self):
        application = tray_controller.TrayApplication(
            ROOT,
            self.config_path,
            ROOT / "assets" / "Clean-Brain.ico",
            resident_python=Path(sys.executable).with_name("pythonw.exe"),
        )
        try:
            with mock.patch.object(os, "startfile", create=True) as startfile:
                application._open_data()
            startfile.assert_called_once_with(self.config_path.parent)
        finally:
            application.manager.close()
            application.tray_stop_event.close()

    @unittest.skipUnless(os.name == "nt", "Windows tray message dispatch")
    def test_double_click_dispatches_visible_status_action(self):
        application = tray_controller.TrayApplication(
            ROOT,
            self.config_path,
            ROOT / "assets" / "Clean-Brain.ico",
            resident_python=Path(sys.executable).with_name("pythonw.exe"),
        )
        try:
            with mock.patch.object(application, "_launch_action") as launch:
                result = application._window_proc(
                    123,
                    tray_controller.WM_TRAY,
                    0,
                    tray_controller.WM_LBUTTONDBLCLK,
                )
            self.assertEqual(result, 0)
            launch.assert_called_once_with("status")
        finally:
            application.manager.close()
            application.tray_stop_event.close()

    @unittest.skipUnless(os.name == "nt", "actual Windows notification-area test")
    def test_actual_pythonw_tray_adds_icon_and_leaves_no_visible_process_window(self):
        desktop = _interactive_desktop_identity()
        if desktop.casefold() != "winsta0\\default":
            self.skipTest(
                "Explorer notification-area integration requires WinSta0\\Default; "
                f"current desktop is {desktop}"
            )
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        if not pythonw.is_file():
            self.skipTest("pythonw.exe is unavailable")
        worker_harness = self.temp / "tray-resident-worker-harness.py"
        worker_harness.write_text(
            "import runpy,sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
            "from tests.test_sqlite_faiss_consistency_regression import common\n"
            f"runpy.run_path({str(SCRIPTS / 'resident_worker.py')!r}, run_name='__main__')\n",
            encoding="utf-8",
        )
        command = [
            str(pythonw),
            str(SCRIPTS / "tray_controller.py"),
            "--app-dir",
            str(ROOT),
            "--config",
            str(self.config_path),
            "--icon",
            str(ROOT / "assets" / "Clean-Brain.ico"),
            "--resident-python",
            str(pythonw),
            "--resident-worker",
            str(worker_harness),
        ]
        environment = os.environ.copy()
        environment["MEMORY_MATRIX_SUPPRESS_DIALOGS"] = "1"
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=tray_controller.CREATE_NO_WINDOW,
        )
        state_path = self.config_path.parent / "tray-state.json"
        try:
            deadline = time.monotonic() + 20
            state = None
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    tray_log = self.config_path.parent / "logs" / "tray.log"
                    detail = tray_log.read_text("utf-8") if tray_log.is_file() else ""
                    self.fail(
                        f"pythonw tray exited with {process.returncode} before readiness: {detail}"
                    )
                if state_path.is_file():
                    try:
                        state = json.loads(state_path.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        state = None
                    if state and state.get("icon_added") and state.get("resident_pid"):
                        break
                time.sleep(0.1)
            self.assertIsNotNone(state, "tray did not publish readiness state")
            self.assertTrue(state["icon_added"])
            self.assertTrue(state["resident_running"])
            self.assertEqual(Path(state["icon_path"]), ROOT / "assets" / "Clean-Brain.ico")
            self.assertEqual(
                _visible_windows_for({int(state["tray_pid"]), int(state["resident_pid"])}),
                [],
            )

            duplicate = subprocess.Popen(
                command,
                cwd=ROOT,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=tray_controller.CREATE_NO_WINDOW,
            )
            self.assertEqual(duplicate.wait(timeout=10), 2)
            self.assertTrue(process.poll() is None)

            self.assertTrue(tray_ipc.request_tray_stop(self.config_path, wait_seconds=20))
            self.assertEqual(process.wait(timeout=10), 0)
            self.assertFalse(state_path.exists())
            self.assertFalse(tray_ipc.tray_lock_is_owned(self.config_path))
            self.assertFalse(
                tray_controller.ResidentManager(
                    ROOT,
                    self.config_path,
                    python_executable=pythonw,
                    worker_script=worker_harness,
                ).running
            )
        finally:
            if process.poll() is None:
                tray_ipc.request_tray_stop(self.config_path, wait_seconds=10)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
