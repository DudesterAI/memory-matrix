from __future__ import annotations

import msvcrt
import os
import threading
from contextlib import contextmanager
from pathlib import Path


WRITER_BUSY_MESSAGE = "Memory Matrix derived-state writer is already running."


class WriterLockUnavailable(RuntimeError):
    pass


class _WriterState:
    def __init__(self):
        self.mutex = threading.RLock()
        self.owner_thread = None
        self.depth = 0
        self.handle = None


class _WriterToken:
    def __init__(self, key, state):
        self.key = key
        self.state = state
        self.active = True


_states_guard = threading.Lock()
_states = {}


def writer_lock_path(db_path) -> Path:
    database = Path(db_path).resolve()
    return database.parent / "resident.lock"


def _state_for(path: Path):
    key = os.path.normcase(os.path.abspath(str(path)))
    with _states_guard:
        state = _states.get(key)
        if state is None:
            state = _WriterState()
            _states[key] = state
    return key, state


def acquire_writer_lock(db_path):
    path = writer_lock_path(db_path)
    key, state = _state_for(path)
    if not state.mutex.acquire(blocking=False):
        return None
    thread_id = threading.get_ident()
    if state.depth:
        if state.owner_thread != thread_id:
            state.mutex.release()
            return None
        state.depth += 1
        return _WriterToken(key, state)

    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            handle.close()
            state.mutex.release()
            return None
        state.owner_thread = thread_id
        state.depth = 1
        state.handle = handle
        return _WriterToken(key, state)
    except Exception:
        handle.close()
        state.mutex.release()
        raise


def writer_lock_is_owned(db_path) -> bool:
    """Probe an existing writer lock without creating files or taking ownership."""
    path = writer_lock_path(db_path)
    key = os.path.normcase(os.path.abspath(str(path)))
    with _states_guard:
        state = _states.get(key)
        if state is not None and state.depth:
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
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            pass
        return False
    finally:
        handle.close()


def release_writer_lock(token):
    if token is None or not token.active:
        raise RuntimeError("writer lock token is missing or already released")
    state = token.state
    if state.owner_thread != threading.get_ident() or state.depth < 1:
        raise RuntimeError("writer lock must be released by its owning thread")
    token.active = False
    state.depth -= 1
    try:
        if state.depth == 0:
            handle = state.handle
            state.handle = None
            state.owner_thread = None
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            finally:
                handle.close()
    finally:
        state.mutex.release()


@contextmanager
def writer_ownership(db_path):
    token = acquire_writer_lock(db_path)
    if token is None:
        print(WRITER_BUSY_MESSAGE)
        raise WriterLockUnavailable(WRITER_BUSY_MESSAGE)
    try:
        yield token
    finally:
        release_writer_lock(token)
