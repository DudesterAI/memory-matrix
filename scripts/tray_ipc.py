from __future__ import annotations

import ctypes
import hashlib
import msvcrt
import os
import threading
import time
from pathlib import Path


if os.name == "nt":
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateEventW.argtypes = (
        ctypes.c_void_p,
        ctypes.c_bool,
        ctypes.c_bool,
        ctypes.c_wchar_p,
    )
    _kernel32.CreateEventW.restype = ctypes.c_void_p
    _kernel32.OpenEventW.argtypes = (
        ctypes.c_ulong,
        ctypes.c_bool,
        ctypes.c_wchar_p,
    )
    _kernel32.OpenEventW.restype = ctypes.c_void_p
    _kernel32.SetEvent.argtypes = (ctypes.c_void_p,)
    _kernel32.SetEvent.restype = ctypes.c_bool
    _kernel32.ResetEvent.argtypes = (ctypes.c_void_p,)
    _kernel32.ResetEvent.restype = ctypes.c_bool
    _kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
    _kernel32.WaitForSingleObject.restype = ctypes.c_ulong
    _kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    _kernel32.CloseHandle.restype = ctypes.c_bool

    EVENT_MODIFY_STATE = 0x0002
    SYNCHRONIZE = 0x00100000
    WAIT_OBJECT_0 = 0
    WAIT_TIMEOUT = 258


class TrayLockToken:
    def __init__(self, path: Path, handle):
        self.path = path
        self.handle = handle
        self.active = True


_local_guard = threading.Lock()
_local_owned: set[str] = set()


def _normalized(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path.resolve(strict=False))))


def tray_lock_path(config_path: Path) -> Path:
    return Path(config_path).resolve(strict=False).parent / "tray.lock"


def _event_identity(config_path: Path) -> str:
    return hashlib.sha256(
        _normalized(Path(config_path)).encode("utf-8", errors="strict")
    ).hexdigest()


def tray_stop_event_name(config_path: Path) -> str:
    return f"Local\\MemoryMatrixTrayStop-{_event_identity(config_path)}"


def resident_stop_event_name(config_path: Path) -> str:
    return f"Local\\MemoryMatrixResidentStop-{_event_identity(config_path)}"


def acquire_tray_lock(config_path: Path) -> TrayLockToken | None:
    path = tray_lock_path(config_path)
    key = _normalized(path)
    with _local_guard:
        if key in _local_owned:
            return None
        _local_owned.add(key)

    handle = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("a+b")
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            handle.close()
            with _local_guard:
                _local_owned.discard(key)
            return None
        return TrayLockToken(path, handle)
    except Exception:
        if handle is not None and not handle.closed:
            handle.close()
        with _local_guard:
            _local_owned.discard(key)
        raise


def release_tray_lock(token: TrayLockToken) -> None:
    if token is None or not token.active:
        raise RuntimeError("tray lock token is missing or already released")
    token.active = False
    key = _normalized(token.path)
    try:
        token.handle.seek(0)
        msvcrt.locking(token.handle.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        token.handle.close()
        with _local_guard:
            _local_owned.discard(key)
    try:
        token.path.unlink()
    except (FileNotFoundError, PermissionError, OSError):
        pass


def tray_lock_is_owned(config_path: Path) -> bool:
    path = tray_lock_path(config_path)
    key = _normalized(path)
    with _local_guard:
        if key in _local_owned:
            return True
    try:
        handle = path.open("r+b")
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return True
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return False
    finally:
        handle.close()


class NamedEvent:
    def __init__(self, name: str, *, create: bool = False, reset: bool = False):
        if os.name != "nt":
            raise OSError("named process events require Windows")
        self.name = name
        if create:
            handle = _kernel32.CreateEventW(None, True, False, name)
        else:
            handle = _kernel32.OpenEventW(
                EVENT_MODIFY_STATE | SYNCHRONIZE, False, name
            )
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self.handle = handle
        if reset and not _kernel32.ResetEvent(self.handle):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def signal(self) -> None:
        if not _kernel32.SetEvent(self.handle):
            raise ctypes.WinError(ctypes.get_last_error())

    def reset(self) -> None:
        if not _kernel32.ResetEvent(self.handle):
            raise ctypes.WinError(ctypes.get_last_error())

    def wait(self, timeout_seconds: float) -> bool:
        milliseconds = max(0, min(int(timeout_seconds * 1000), 0xFFFFFFFE))
        result = _kernel32.WaitForSingleObject(self.handle, milliseconds)
        if result == WAIT_OBJECT_0:
            return True
        if result == WAIT_TIMEOUT:
            return False
        raise ctypes.WinError(ctypes.get_last_error())

    def is_set(self) -> bool:
        return self.wait(0)

    def close(self) -> None:
        handle = getattr(self, "handle", None)
        if handle:
            self.handle = None
            _kernel32.CloseHandle(handle)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


def signal_named_event(name: str) -> bool:
    try:
        event = NamedEvent(name)
    except OSError:
        return False
    try:
        event.signal()
        return True
    finally:
        event.close()


def request_tray_stop(config_path: Path, wait_seconds: float = 20) -> bool:
    config_path = Path(config_path)
    if not tray_lock_is_owned(config_path):
        return True
    if not signal_named_event(tray_stop_event_name(config_path)):
        return False
    deadline = time.monotonic() + max(0, wait_seconds)
    while time.monotonic() < deadline:
        if not tray_lock_is_owned(config_path):
            return True
        time.sleep(0.1)
    return not tray_lock_is_owned(config_path)
