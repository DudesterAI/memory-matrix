from __future__ import annotations

import argparse
import ctypes
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from installed_mcp import (
    McpState,
    inspect_mcp_configuration,
    lm_studio_mcp_path,
    lm_studio_user_dir,
)
from tray_ipc import (
    NamedEvent,
    acquire_tray_lock,
    release_tray_lock,
    resident_stop_event_name,
    tray_stop_event_name,
)
from writer_lock import writer_lock_is_owned


CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_CONSOLE = 0x00000010


@dataclass(frozen=True)
class TrayStatus:
    db_path: Path
    db_exists: bool
    db_size_bytes: int | None
    db_size_text: str
    conversation_count: int
    source_count: int
    chunk_count: int
    memory_generation: str | None
    semantic_status: str
    mcp_status: str


def _resolved_config(config_path: Path) -> dict:
    config_path = Path(config_path).resolve(strict=False)
    document = json.loads(config_path.read_text(encoding="utf-8"))
    base = Path(__file__).resolve().parents[1]
    result = dict(document)
    result["conversation_dir"] = os.path.expandvars(result["conversation_dir"])
    for key in ("db_path", "faiss_index_path", "faiss_ids_path"):
        path = Path(os.path.expandvars(result[key])).expanduser()
        if not path.is_absolute():
            path = base / path
        result[key] = str(path.resolve(strict=False))
    manifest = Path(
        os.path.expandvars(
            result.get("faiss_manifest_path")
            or str(Path(result["faiss_index_path"]).with_suffix(".manifest.json"))
        )
    ).expanduser()
    if not manifest.is_absolute():
        manifest = base / manifest
    result["faiss_manifest_path"] = str(manifest.resolve(strict=False))
    return result


def human_file_size(size: int) -> str:
    value = float(size)
    for unit in ("bytes", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} bytes" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    raise AssertionError("unreachable")


def _semantic_status(cfg: dict, sqlite_generation: str | None) -> str:
    manifest_path = Path(cfg["faiss_manifest_path"])
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("format_version") != 1:
            return "invalid; rebuild required"
        generation = manifest.get("generation")
        if not sqlite_generation or generation != sqlite_generation:
            return "rebuild required"
        count = manifest.get("vector_count")
        if type(count) is not int or count < 0:
            return "invalid; rebuild required"
        if manifest.get("empty") is True:
            return "current (empty)" if count == 0 else "invalid; rebuild required"
        index_name = manifest.get("index_file")
        ids_name = manifest.get("ids_file")
        if not (
            isinstance(index_name, str)
            and isinstance(ids_name, str)
            and Path(index_name).name == index_name
            and Path(ids_name).name == ids_name
            and (manifest_path.parent / index_name).is_file()
            and (manifest_path.parent / ids_name).is_file()
        ):
            return "incomplete; rebuild required"
        return f"current ({count} vectors)"
    except FileNotFoundError:
        return "not built"
    except Exception:
        return "invalid; rebuild required"


def _mcp_status(app_dir: Path, config_path: Path) -> str:
    try:
        inspection = inspect_mcp_configuration(
            lm_studio_mcp_path(),
            app_dir,
            config_path,
            expected_user_dir=lm_studio_user_dir(),
        )
    except Exception:
        return "Invalid"
    return {
        McpState.CONFIGURED: "Configured",
        McpState.NEEDS_CONFIGURATION: "Needs Configuration",
        McpState.NEEDS_REPAIR: "Needs Repair",
        McpState.FILE_ABSENT: "File Absent",
        McpState.FILE_INVALID: "Invalid",
        McpState.USER_DATA_NOT_FOUND: "LM Studio Not Found",
    }[inspection.state]


def read_status(config_path: Path, app_dir: Path | None = None) -> TrayStatus:
    app_dir = Path(app_dir or Path(__file__).resolve().parents[1]).resolve(strict=False)
    cfg = _resolved_config(config_path)
    database = Path(cfg["db_path"])
    if not database.is_file():
        return TrayStatus(
            database,
            False,
            None,
            "Not yet created",
            0,
            0,
            0,
            None,
            "not built",
            _mcp_status(app_dir, config_path),
        )

    connection = None
    try:
        connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
        connection.execute("PRAGMA query_only=ON")
        conversation_count = int(
            connection.execute(
                "SELECT COUNT(DISTINCT conversation_id) FROM chunks"
            ).fetchone()[0]
        )
        chunk_count = int(connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        source_count = int(
            connection.execute("SELECT COUNT(*) FROM source_files").fetchone()[0]
        )
        row = connection.execute(
            "SELECT value FROM memory_meta WHERE key='memory_generation'"
        ).fetchone()
        generation = row[0] if row and isinstance(row[0], str) else None
    except (OSError, sqlite3.Error):
        conversation_count = source_count = chunk_count = 0
        generation = None
    finally:
        if connection is not None:
            connection.close()
    size = database.stat().st_size
    return TrayStatus(
        database,
        True,
        size,
        human_file_size(size),
        conversation_count,
        source_count,
        chunk_count,
        generation,
        _semantic_status(cfg, generation),
        _mcp_status(app_dir, config_path),
    )


def action_command(app_dir: Path, action: str) -> list[str]:
    app_dir = Path(app_dir).resolve(strict=False)
    commands = {
        "status": [str(app_dir / "Memory Matrix Configuration Check.cmd")],
        "reconcile": [
            str(app_dir / "Memory Matrix Maintenance.cmd"),
            "reconcile",
        ],
        "maintenance": [str(app_dir / "Memory Matrix Maintenance.cmd")],
        "self-test": [str(app_dir / "Memory Matrix Self-Test.cmd")],
    }
    try:
        return commands[action]
    except KeyError as exc:
        raise ValueError(f"unknown tray action: {action}") from exc


def interactive_action_command(
    app_dir: Path, config_path: Path, action: str
) -> list[str]:
    app_dir = Path(app_dir).resolve(strict=False)
    config_path = Path(config_path).resolve(strict=False)
    if action not in {
        "status",
        "reconcile",
        "maintenance",
        "self-test",
        "configure-mcp",
    }:
        raise ValueError(f"unknown tray action: {action}")
    return [
        str((app_dir / "runtime" / "python.exe").resolve(strict=False)),
        str((app_dir / "scripts" / "interactive_action.py").resolve(strict=False)),
        "--app-dir",
        str(app_dir),
        "--config",
        str(config_path),
        action,
    ]


class ResidentManager:
    def __init__(
        self,
        app_dir: Path,
        config_path: Path,
        *,
        python_executable: Path | None = None,
        worker_script: Path | None = None,
    ):
        self.app_dir = Path(app_dir).resolve(strict=False)
        self.config_path = Path(config_path).resolve(strict=False)
        self.python_executable = Path(
            python_executable or self.app_dir / "runtime" / "pythonw.exe"
        ).resolve(strict=False)
        self.worker_script = Path(
            worker_script or self.app_dir / "scripts" / "resident_worker.py"
        ).resolve(strict=False)
        self.stop_event_name = resident_stop_event_name(self.config_path)
        self.stop_event: NamedEvent | None = None
        self.process: subprocess.Popen | None = None
        self.adopted_existing = False

    @property
    def database_path(self) -> Path:
        return Path(_resolved_config(self.config_path)["db_path"])

    @property
    def managed_pid(self) -> int | None:
        if self.process is not None and self.process.poll() is None:
            return int(self.process.pid)
        return None

    @property
    def running(self) -> bool:
        if self.process is not None:
            if self.process.poll() is None:
                return True
            self.process = None
        return writer_lock_is_owned(self.database_path)

    def _ensure_event(self, *, reset: bool) -> NamedEvent:
        if self.stop_event is None:
            self.stop_event = NamedEvent(self.stop_event_name, create=True, reset=reset)
        elif reset:
            self.stop_event.reset()
        return self.stop_event

    def start(self, timeout: float = 10) -> bool:
        if self.running:
            self.adopted_existing = True
            self._ensure_event(reset=False)
            return False
        if not self.python_executable.is_file():
            raise FileNotFoundError(f"private pythonw runtime not found: {self.python_executable}")
        if not self.worker_script.is_file():
            raise FileNotFoundError(f"resident worker not found: {self.worker_script}")
        self._ensure_event(reset=True)
        logs = self.config_path.parent / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        environment = os.environ.copy()
        environment["MEMORY_MATRIX_CONFIG_PATH"] = str(self.config_path)
        command = [
            str(self.python_executable),
            str(self.worker_script),
            "--config",
            str(self.config_path),
            "--stop-event",
            self.stop_event_name,
        ]
        with (logs / "resident.log").open("a", encoding="utf-8") as log:
            self.process = subprocess.Popen(
                command,
                cwd=self.app_dir,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                close_fds=True,
                creationflags=CREATE_NO_WINDOW,
            )
        deadline = time.monotonic() + max(0, timeout)
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                code = self.process.returncode
                self.process = None
                raise RuntimeError(f"resident exited during startup with code {code}")
            if writer_lock_is_owned(self.database_path):
                self.adopted_existing = False
                return True
            time.sleep(0.05)
        self.stop(timeout=timeout)
        raise TimeoutError("resident did not acquire writer ownership before timeout")

    def stop(self, timeout: float = 15) -> bool:
        if not self.running:
            return True
        event = self._ensure_event(reset=False)
        event.signal()
        controlled_process = self.process
        deadline = time.monotonic() + max(0, timeout)
        while time.monotonic() < deadline:
            process_exited = (
                controlled_process is None or controlled_process.poll() is not None
            )
            if process_exited and not writer_lock_is_owned(self.database_path):
                if controlled_process is not None:
                    controlled_process.wait(timeout=1)
                self.process = None
                self.adopted_existing = False
                event.close()
                self.stop_event = None
                return True
            time.sleep(0.1)
        return False

    def restart(self, timeout: float = 15) -> bool:
        if not self.stop(timeout=timeout):
            return False
        return self.start(timeout=timeout)

    def close(self) -> None:
        if self.stop_event is not None:
            self.stop_event.close()
            self.stop_event = None


if os.name == "nt":
    from ctypes import wintypes

    WM_DESTROY = 0x0002
    WM_CLOSE = 0x0010
    WM_COMMAND = 0x0111
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205
    WM_CONTEXTMENU = 0x007B
    WM_TRAY = 0x0400 + 27
    NIM_ADD = 0
    NIM_DELETE = 2
    NIF_MESSAGE = 0x0001
    NIF_ICON = 0x0002
    NIF_TIP = 0x0004
    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x0010
    LR_DEFAULTSIZE = 0x0040
    MF_STRING = 0
    MF_SEPARATOR = 0x0800
    MF_GRAYED = 0x0001
    TPM_RIGHTBUTTON = 0x0002
    TPM_RETURNCMD = 0x0100
    IDI_APPLICATION = 32512

    CMD_STATUS = 1001
    CMD_RECONCILE = 1002
    CMD_OPEN_DATA = 1003
    CMD_SELF_TEST = 1004
    CMD_MAINTENANCE = 1005
    CMD_RESTART = 1006
    CMD_STOP = 1007
    CMD_QUIT = 1008
    CMD_CONFIGURE_MCP = 1009

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(
        LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )

    class WNDCLASSW(ctypes.Structure):
        _fields_ = (
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        )

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = (
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uTimeoutOrVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", ctypes.c_byte * 16),
            ("hBalloonIcon", wintypes.HICON),
        )

    ctypes.windll.kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
    ctypes.windll.kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    ctypes.windll.user32.RegisterClassW.argtypes = (ctypes.POINTER(WNDCLASSW),)
    ctypes.windll.user32.RegisterClassW.restype = wintypes.ATOM
    ctypes.windll.user32.CreateWindowExW.argtypes = (
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        ctypes.c_void_p,
    )
    ctypes.windll.user32.CreateWindowExW.restype = wintypes.HWND
    ctypes.windll.user32.LoadImageW.argtypes = (
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    )
    ctypes.windll.user32.LoadImageW.restype = wintypes.HANDLE
    ctypes.windll.user32.DefWindowProcW.argtypes = (
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )
    ctypes.windll.user32.DefWindowProcW.restype = LRESULT
    ctypes.windll.shell32.Shell_NotifyIconW.argtypes = (
        wintypes.DWORD,
        ctypes.POINTER(NOTIFYICONDATAW),
    )
    ctypes.windll.shell32.Shell_NotifyIconW.restype = wintypes.BOOL


class TrayApplication:
    def __init__(
        self,
        app_dir: Path,
        config_path: Path,
        icon_path: Path,
        *,
        resident_python: Path | None = None,
        resident_worker: Path | None = None,
    ):
        if os.name != "nt":
            raise OSError("Memory Matrix tray mode requires Windows")
        self.app_dir = Path(app_dir).resolve(strict=False)
        self.config_path = Path(config_path).resolve(strict=False)
        self.icon_path = Path(icon_path).resolve(strict=False)
        self.manager = ResidentManager(
            self.app_dir,
            self.config_path,
            python_executable=resident_python,
            worker_script=resident_worker,
        )
        self.tray_stop_event = NamedEvent(
            tray_stop_event_name(self.config_path), create=True, reset=True
        )
        self.state_path = self.config_path.parent / "tray-state.json"
        self.hwnd = None
        self.icon = None
        self.notify_data = None
        self.icon_added = False
        self._closing = False
        self._stop_thread = None

    def _message_box(self, message: str, flags: int = 0x10) -> None:
        ctypes.windll.user32.MessageBoxW(self.hwnd or 0, message, "Memory Matrix", flags)

    def _write_state(self) -> None:
        document = {
            "format_version": 1,
            "tray_pid": os.getpid(),
            "resident_pid": self.manager.managed_pid,
            "resident_running": self.manager.running,
            "icon_added": self.icon_added,
            "app_dir": str(self.app_dir),
            "config_path": str(self.config_path),
            "icon_path": str(self.icon_path),
        }
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_name(f".{self.state_path.name}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps(document, indent=2), encoding="utf-8")
        os.replace(temporary, self.state_path)

    def _launch_action(self, action: str) -> None:
        command = interactive_action_command(self.app_dir, self.config_path, action)
        missing = [path for path in command[:2] if not Path(path).is_file()]
        if missing:
            self._message_box(f"Installed action is missing:\n{missing[0]}")
            return
        environment = os.environ.copy()
        environment["MEMORY_MATRIX_CONFIG_PATH"] = str(self.config_path)
        try:
            subprocess.Popen(
                command,
                cwd=self.app_dir,
                env=environment,
                close_fds=True,
                creationflags=CREATE_NEW_CONSOLE,
            )
        except OSError as exc:
            self._message_box(
                f"Memory Matrix could not open the interactive action:\n"
                f"{type(exc).__name__}: {exc}"
            )

    def _open_data(self) -> None:
        folder = self.config_path.parent
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(folder)

    def _request_quit(self) -> bool:
        if self._closing:
            return False
        self._closing = True
        try:
            if not self.manager.stop(timeout=20):
                self._message_box(
                    "The resident did not stop cleanly. Memory Matrix remains open to avoid "
                    "orphaning an active derived-state writer."
                )
                self.tray_stop_event.reset()
                self._start_stop_waiter()
                return False
            ctypes.windll.user32.DestroyWindow(self.hwnd)
            return True
        finally:
            self._closing = False

    def _handle_command(self, command: int) -> None:
        if command == CMD_STATUS:
            self._launch_action("status")
        elif command == CMD_RECONCILE:
            self._launch_action("reconcile")
        elif command == CMD_OPEN_DATA:
            self._open_data()
        elif command == CMD_SELF_TEST:
            self._launch_action("self-test")
        elif command == CMD_MAINTENANCE:
            self._launch_action("maintenance")
        elif command == CMD_CONFIGURE_MCP:
            self._launch_action("configure-mcp")
        elif command == CMD_STOP:
            if not self.manager.stop(timeout=20):
                self._message_box("The resident did not stop cleanly and remains active.")
            self._write_state()
        elif command == CMD_RESTART:
            try:
                if not self.manager.restart(timeout=20):
                    self._message_box("The resident could not be restarted safely.")
            except Exception as exc:
                self._message_box(f"Resident restart failed:\n{type(exc).__name__}: {exc}")
            self._write_state()
        elif command == CMD_QUIT:
            self._request_quit()

    def _show_menu(self) -> None:
        user32 = ctypes.windll.user32
        menu = user32.CreatePopupMenu()
        status = read_status(self.config_path, self.app_dir)
        running = self.manager.running
        labels = (
            f"Memory Matrix — {'Running' if running else 'Stopped'}",
            f"Database: {status.db_size_text}",
            f"Location: {status.db_path}",
            f"Indexed: {status.conversation_count} conversations, {status.chunk_count} chunks",
            f"Semantic: {status.semantic_status}",
            f"LM Studio MCP: {status.mcp_status}",
        )
        for label in labels:
            user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, label)
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        for command, label in (
            (CMD_STATUS, "Status / Configuration Check"),
            (CMD_CONFIGURE_MCP, "Configure / Repair MCP"),
            (CMD_RECONCILE, "Ingest / Reconcile Conversations"),
            (CMD_OPEN_DATA, "Open Memory Matrix Data Folder"),
            (CMD_SELF_TEST, "Run Self-Test"),
            (CMD_MAINTENANCE, "Maintenance"),
        ):
            user32.AppendMenuW(menu, MF_STRING, command, label)
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, CMD_RESTART, "Restart Resident")
        user32.AppendMenuW(menu, MF_STRING, CMD_STOP, "Stop Resident")
        user32.AppendMenuW(menu, MF_STRING, CMD_QUIT, "Quit Memory Matrix")
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        user32.SetForegroundWindow(self.hwnd)
        command = user32.TrackPopupMenu(
            menu,
            TPM_RIGHTBUTTON | TPM_RETURNCMD,
            point.x,
            point.y,
            0,
            self.hwnd,
            None,
        )
        user32.DestroyMenu(menu)
        if command:
            self._handle_command(int(command))

    def _window_proc(self, hwnd, message, wparam, lparam):
        if message == WM_TRAY:
            if lparam == WM_LBUTTONDBLCLK:
                self._handle_command(CMD_STATUS)
            elif lparam in (WM_RBUTTONUP, WM_CONTEXTMENU):
                self._show_menu()
            return 0
        if message == WM_COMMAND:
            self._handle_command(int(wparam) & 0xFFFF)
            return 0
        if message == WM_CLOSE:
            self._request_quit()
            return 0
        if message == WM_DESTROY:
            ctypes.windll.user32.PostQuitMessage(0)
            return 0
        return ctypes.windll.user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def _start_stop_waiter(self) -> None:
        def wait_for_stop():
            if self.tray_stop_event.wait(365 * 24 * 60 * 60):
                if self.hwnd:
                    ctypes.windll.user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

        self._stop_thread = threading.Thread(target=wait_for_stop, daemon=True)
        self._stop_thread.start()

    def run(self) -> int:
        try:
            try:
                self.manager.start(timeout=15)
            except Exception:
                # A stopped/error tray remains useful for status, self-test, and restart.
                pass
            hinstance = ctypes.windll.kernel32.GetModuleHandleW(None)
            class_name = f"MemoryMatrixTrayWindow-{os.getpid()}"
            self._wndproc = WNDPROC(self._window_proc)
            window_class = WNDCLASSW()
            window_class.lpfnWndProc = self._wndproc
            window_class.hInstance = hinstance
            window_class.lpszClassName = class_name
            atom = ctypes.windll.user32.RegisterClassW(ctypes.byref(window_class))
            if not atom:
                raise ctypes.WinError(ctypes.get_last_error())
            self.hwnd = ctypes.windll.user32.CreateWindowExW(
                0, class_name, "Memory Matrix", 0, 0, 0, 0, 0, 0, 0, hinstance, None
            )
            if not self.hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            self.icon = ctypes.windll.user32.LoadImageW(
                None,
                str(self.icon_path),
                IMAGE_ICON,
                0,
                0,
                LR_LOADFROMFILE | LR_DEFAULTSIZE,
            )
            if not self.icon:
                raise RuntimeError(f"Memory Matrix tray icon could not be loaded: {self.icon_path}")
            self.notify_data = NOTIFYICONDATAW()
            self.notify_data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            self.notify_data.hWnd = self.hwnd
            self.notify_data.uID = 1
            self.notify_data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            self.notify_data.uCallbackMessage = WM_TRAY
            self.notify_data.hIcon = self.icon
            self.notify_data.szTip = "Memory Matrix"
            if not ctypes.windll.shell32.Shell_NotifyIconW(
                NIM_ADD, ctypes.byref(self.notify_data)
            ):
                error = ctypes.get_last_error()
                raise RuntimeError(
                    "Windows rejected the Memory Matrix notification icon "
                    f"(error={error}, hwnd={int(self.hwnd)}, icon={int(self.icon)}, "
                    f"structure={ctypes.sizeof(NOTIFYICONDATAW)})"
                )
            self.icon_added = True
            self._write_state()
            self._start_stop_waiter()
            message = wintypes.MSG()
            while ctypes.windll.user32.GetMessageW(ctypes.byref(message), 0, 0, 0) > 0:
                ctypes.windll.user32.TranslateMessage(ctypes.byref(message))
                ctypes.windll.user32.DispatchMessageW(ctypes.byref(message))
            return 0
        finally:
            if self.manager.running:
                self.manager.stop(timeout=20)
            if self.icon_added and self.notify_data is not None:
                ctypes.windll.shell32.Shell_NotifyIconW(
                    NIM_DELETE, ctypes.byref(self.notify_data)
                )
            if self.icon:
                ctypes.windll.user32.DestroyIcon(self.icon)
            self.manager.close()
            self.tray_stop_event.close()
            self.state_path.unlink(missing_ok=True)


def _show_fatal(message: str) -> None:
    if os.name == "nt" and os.environ.get("MEMORY_MATRIX_SUPPRESS_DIALOGS") != "1":
        ctypes.windll.user32.MessageBoxW(0, message, "Memory Matrix", 0x10)
    else:
        print(message, file=sys.stderr)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--app-dir", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument(
        "--config",
        default=os.environ.get(
            "MEMORY_MATRIX_CONFIG_PATH",
            str(
                Path(os.environ.get("LOCALAPPDATA", Path.home()))
                / "Memory Matrix"
                / "config.json"
            ),
        ),
    )
    parser.add_argument("--icon")
    parser.add_argument("--resident-python")
    parser.add_argument("--resident-worker")
    args = parser.parse_args(argv)
    app_dir = Path(args.app_dir).resolve(strict=False)
    config_path = Path(args.config).resolve(strict=False)
    icon_path = Path(args.icon or app_dir / "assets" / "Clean-Brain.ico").resolve(
        strict=False
    )
    ownership = acquire_tray_lock(config_path)
    if ownership is None:
        return 2
    try:
        application = TrayApplication(
            app_dir,
            config_path,
            icon_path,
            resident_python=Path(args.resident_python) if args.resident_python else None,
            resident_worker=Path(args.resident_worker) if args.resident_worker else None,
        )
        return application.run()
    except Exception as exc:
        log_path = config_path.parent / "logs" / "tray.log"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as log:
                log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(exc).__name__}: {exc}\n")
        except Exception:
            pass
        _show_fatal(f"Memory Matrix tray failed:\n{type(exc).__name__}: {exc}")
        return 1
    finally:
        release_tray_lock(ownership)


if __name__ == "__main__":
    raise SystemExit(main())
