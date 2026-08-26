from __future__ import annotations

import copy
import json
import os
import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Callable


SERVER_NAME = "memory-matrix"
SNIPPET_NAME = "mcp-memory-matrix.json"
BACKUP_MARKER = ".memory-matrix-backup-"


class McpConfigurationError(RuntimeError):
    pass


class McpState(str, Enum):
    CONFIGURED = "CONFIGURED"
    NEEDS_CONFIGURATION = "NEEDS CONFIGURATION"
    NEEDS_REPAIR = "NEEDS REPAIR"
    FILE_ABSENT = "MCP FILE ABSENT"
    FILE_INVALID = "MCP FILE INVALID"
    USER_DATA_NOT_FOUND = "LM STUDIO USER DATA NOT FOUND"


@dataclass(frozen=True)
class McpInspection:
    state: McpState
    path: Path
    problems: tuple[str, ...] = ()
    document: dict | None = None
    original_bytes: bytes | None = None


@dataclass(frozen=True)
class McpChangeResult:
    state: McpState
    path: Path
    changed: bool
    message: str
    backup_path: Path | None = None
    cancelled: bool = False
    rolled_back: bool = False


def installed_mcp_entry(app_dir: Path, config_path: Path) -> dict:
    """Return the single authoritative MCP entry for a standalone install."""
    app_dir = Path(app_dir).resolve(strict=False)
    config_path = Path(config_path).resolve(strict=False)
    return {
        "command": str(app_dir / "runtime" / "python.exe"),
        "args": [str(app_dir / "scripts" / "mcp_server.py")],
        "cwd": str(app_dir),
        "env": {"MEMORY_MATRIX_CONFIG_PATH": str(config_path)},
    }


def installed_mcp_document(app_dir: Path, config_path: Path) -> dict:
    return {"mcpServers": {SERVER_NAME: installed_mcp_entry(app_dir, config_path)}}


def lm_studio_user_dir(user_profile: Path | None = None) -> Path:
    profile = Path(user_profile or os.environ.get("USERPROFILE") or Path.home()).expanduser()
    return (profile / ".lmstudio").resolve(strict=False)


def lm_studio_mcp_path(user_profile: Path | None = None) -> Path:
    return lm_studio_user_dir(user_profile) / "mcp.json"


def snippet_path(config_path: Path) -> Path:
    return Path(config_path).resolve(strict=False).parent / SNIPPET_NAME


def _json_bytes(document: dict) -> bytes:
    return (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _write_exclusive(path: Path, content: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = -1
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _temporary_path(path: Path) -> Path:
    return path.with_name(
        f".{path.name}.memory-matrix-{os.getpid()}-{uuid.uuid4().hex}.tmp"
    )


def _atomic_create_document(path: Path, document: dict) -> None:
    """Publish a new file without replacing a file that appeared concurrently."""
    path = Path(path)
    temporary = _temporary_path(path)
    try:
        _write_exclusive(temporary, _json_bytes(document))
        try:
            os.link(temporary, path)
        except FileExistsError as exc:
            raise McpConfigurationError(
                "LM Studio mcp.json appeared while Memory Matrix was preparing it; no file was changed."
            ) from exc
    finally:
        temporary.unlink(missing_ok=True)


def _atomic_write_document(
    path: Path,
    document: dict,
    expected_original: bytes,
    *,
    before_publish: Callable[[], None] | None = None,
) -> None:
    path = Path(path)
    temporary = _temporary_path(path)
    try:
        _write_exclusive(temporary, _json_bytes(document))
        if before_publish is not None:
            before_publish()
        try:
            current = path.read_bytes()
        except FileNotFoundError as exc:
            raise McpConfigurationError(
                "LM Studio mcp.json changed before publication; no Memory Matrix update was published."
            ) from exc
        if current != expected_original:
            raise McpConfigurationError(
                "LM Studio mcp.json changed before publication; no Memory Matrix update was published."
            )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def write_installed_mcp_snippet(app_dir: Path, config_path: Path) -> Path:
    destination = snippet_path(config_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    content = installed_mcp_document(app_dir, config_path)
    if destination.exists():
        _atomic_write_document(destination, content, destination.read_bytes())
    else:
        _atomic_create_document(destination, content)
    return destination


def _same_path(actual, expected) -> bool:
    if not isinstance(actual, str):
        return False
    try:
        actual_path = Path(actual).expanduser().resolve(strict=False)
        expected_path = Path(expected).expanduser().resolve(strict=False)
    except (OSError, ValueError):
        return False
    return os.path.normcase(str(actual_path)) == os.path.normcase(str(expected_path))


def validate_installed_mcp_entry(entry, app_dir: Path, config_path: Path) -> list[str]:
    expected = installed_mcp_entry(app_dir, config_path)
    if not isinstance(entry, dict):
        return ["memory-matrix entry is not a JSON object"]
    problems = []
    if not _same_path(entry.get("command"), expected["command"]):
        problems.append(f"command must be {expected['command']}")
    args = entry.get("args")
    if not (
        isinstance(args, list)
        and len(args) == 1
        and _same_path(args[0], expected["args"][0])
    ):
        problems.append(f"args must contain only {expected['args'][0]}")
    if not _same_path(entry.get("cwd"), expected["cwd"]):
        problems.append(f"cwd must be {expected['cwd']}")
    environment = entry.get("env")
    if not isinstance(environment, dict):
        problems.append("env must be a JSON object")
    elif not _same_path(
        environment.get("MEMORY_MATRIX_CONFIG_PATH"),
        expected["env"]["MEMORY_MATRIX_CONFIG_PATH"],
    ):
        problems.append(
            "MEMORY_MATRIX_CONFIG_PATH must be "
            + expected["env"]["MEMORY_MATRIX_CONFIG_PATH"]
        )
    return problems


def _validated_target(
    mcp_path: Path, expected_user_dir: Path | None
) -> tuple[Path, Path]:
    path = Path(mcp_path).expanduser().resolve(strict=False)
    user_dir = Path(expected_user_dir or path.parent).expanduser().resolve(strict=False)
    if path.name.casefold() != "mcp.json" or path.parent != user_dir:
        raise McpConfigurationError(
            f"Refusing to modify an unexpected MCP path: {path}. Expected {user_dir / 'mcp.json'}."
        )
    return path, user_dir


def inspect_mcp_configuration(
    mcp_path: Path,
    app_dir: Path,
    config_path: Path,
    *,
    expected_user_dir: Path | None = None,
) -> McpInspection:
    path, user_dir = _validated_target(mcp_path, expected_user_dir)
    if not user_dir.is_dir():
        return McpInspection(McpState.USER_DATA_NOT_FOUND, path)
    try:
        original = path.read_bytes()
    except FileNotFoundError:
        return McpInspection(McpState.FILE_ABSENT, path)
    except OSError as exc:
        return McpInspection(
            McpState.FILE_INVALID,
            path,
            (f"mcp.json is unreadable: {type(exc).__name__}: {exc}",),
        )
    try:
        document = json.loads(original.decode("utf-8-sig"))
    except Exception as exc:
        return McpInspection(
            McpState.FILE_INVALID,
            path,
            (f"mcp.json is malformed JSON: {type(exc).__name__}: {exc}",),
            original_bytes=original,
        )
    if not isinstance(document, dict):
        return McpInspection(
            McpState.FILE_INVALID,
            path,
            ("mcp.json top level must be a JSON object",),
            original_bytes=original,
        )
    if "mcpServers" not in document:
        return McpInspection(
            McpState.NEEDS_CONFIGURATION,
            path,
            document=document,
            original_bytes=original,
        )
    servers = document["mcpServers"]
    if not isinstance(servers, dict):
        return McpInspection(
            McpState.FILE_INVALID,
            path,
            ("mcpServers must be a JSON object",),
            document=document,
            original_bytes=original,
        )
    if SERVER_NAME not in servers:
        return McpInspection(
            McpState.NEEDS_CONFIGURATION,
            path,
            document=document,
            original_bytes=original,
        )
    problems = tuple(
        validate_installed_mcp_entry(servers[SERVER_NAME], app_dir, config_path)
    )
    return McpInspection(
        McpState.NEEDS_REPAIR if problems else McpState.CONFIGURED,
        path,
        problems,
        document,
        original,
    )


def inspect_lm_studio_mcp(
    mcp_path: Path, app_dir: Path, config_path: Path
) -> tuple[str, list[str]]:
    """Compatibility facade for older read-only callers."""
    inspection = inspect_mcp_configuration(
        mcp_path, app_dir, config_path, expected_user_dir=Path(mcp_path).parent
    )
    if inspection.state == McpState.CONFIGURED:
        return "VALID", []
    if inspection.state in {
        McpState.FILE_ABSENT,
        McpState.NEEDS_CONFIGURATION,
        McpState.USER_DATA_NOT_FOUND,
    }:
        return "ABSENT", list(inspection.problems)
    return "INVALID", list(inspection.problems)


def backup_paths(mcp_path: Path) -> list[Path]:
    path = Path(mcp_path)
    return sorted(
        (
            candidate
            for candidate in path.parent.glob(path.name + BACKUP_MARKER + "*")
            if candidate.is_file()
        ),
        key=lambda candidate: candidate.name,
    )


def _create_backup(path: Path, original: bytes) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = path.with_name(path.name + BACKUP_MARKER + timestamp)
    candidate = base
    suffix = 1
    while True:
        try:
            _write_exclusive(candidate, original)
            return candidate
        except FileExistsError:
            candidate = base.with_name(f"{base.name}-{suffix}")
            suffix += 1


def _merged_document(
    inspection: McpInspection, app_dir: Path, config_path: Path
) -> dict:
    document = copy.deepcopy(inspection.document or {})
    servers = document.setdefault("mcpServers", {})
    existing = servers.get(SERVER_NAME)
    merged = copy.deepcopy(existing) if isinstance(existing, dict) else {}
    expected = installed_mcp_entry(app_dir, config_path)
    merged["command"] = expected["command"]
    merged["args"] = expected["args"]
    merged["cwd"] = expected["cwd"]
    environment = merged.get("env")
    environment = copy.deepcopy(environment) if isinstance(environment, dict) else {}
    environment["MEMORY_MATRIX_CONFIG_PATH"] = expected["env"][
        "MEMORY_MATRIX_CONFIG_PATH"
    ]
    merged["env"] = environment
    servers[SERVER_NAME] = merged
    return document


def _preserves_unrelated(original: dict | None, published: dict | None) -> bool:
    if original is None:
        return True
    if not isinstance(published, dict):
        return False
    for key, value in original.items():
        if key != "mcpServers" and published.get(key) != value:
            return False
    original_servers = original.get("mcpServers", {})
    published_servers = published.get("mcpServers")
    if not isinstance(original_servers, dict) or not isinstance(published_servers, dict):
        return False
    for name, value in original_servers.items():
        if name != SERVER_NAME and published_servers.get(name) != value:
            return False
    original_entry = original_servers.get(SERVER_NAME)
    published_entry = published_servers.get(SERVER_NAME)
    if isinstance(original_entry, dict):
        if not isinstance(published_entry, dict):
            return False
        for key, value in original_entry.items():
            if key not in {"command", "args", "cwd", "env"} and published_entry.get(key) != value:
                return False
        original_env = original_entry.get("env")
        published_env = published_entry.get("env")
        if isinstance(original_env, dict):
            if not isinstance(published_env, dict):
                return False
            for key, value in original_env.items():
                if key != "MEMORY_MATRIX_CONFIG_PATH" and published_env.get(key) != value:
                    return False
    return True


def _replace_with_exact_bytes(path: Path, content: bytes, expected_current: bytes) -> None:
    temporary = _temporary_path(path)
    try:
        _write_exclusive(temporary, content)
        if path.read_bytes() != expected_current:
            raise McpConfigurationError("mcp.json changed during restoration")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _rollback(path: Path, backup: Path, expected_current: bytes) -> None:
    original = backup.read_bytes()
    _replace_with_exact_bytes(path, original, expected_current)
    if path.read_bytes() != original:
        raise McpConfigurationError("MCP rollback verification failed")


def configure_or_repair_mcp(
    mcp_path: Path,
    app_dir: Path,
    config_path: Path,
    *,
    expected_user_dir: Path | None = None,
    confirm: Callable[[str], bool] | None = None,
    before_publish: Callable[[], None] | None = None,
    post_validate: Callable[[McpInspection], bool] | None = None,
) -> McpChangeResult:
    path, user_dir = _validated_target(mcp_path, expected_user_dir)
    inspection = inspect_mcp_configuration(
        path, app_dir, config_path, expected_user_dir=user_dir
    )
    if inspection.state == McpState.USER_DATA_NOT_FOUND:
        raise McpConfigurationError(
            f"LM Studio user data was not found at {user_dir}. No file was created."
        )
    if inspection.state == McpState.FILE_INVALID:
        raise McpConfigurationError(
            "The shared LM Studio mcp.json is malformed or structurally invalid. "
            "It was preserved exactly; automatic repair is blocked."
        )
    if inspection.state == McpState.CONFIGURED:
        return McpChangeResult(
            inspection.state,
            path,
            False,
            "Memory Matrix MCP configuration is already valid. No changes required.",
        )

    document = _merged_document(inspection, app_dir, config_path)
    if inspection.state != McpState.FILE_ABSENT:
        if confirm is None or not confirm(
            "Memory Matrix will back up the existing shared mcp.json and change only "
            "the memory-matrix entry. Continue?"
        ):
            return McpChangeResult(
                inspection.state,
                path,
                False,
                "MCP configuration was not changed.",
                cancelled=True,
            )
        if path.read_bytes() != inspection.original_bytes:
            raise McpConfigurationError(
                "LM Studio mcp.json changed before backup; no update was made."
            )
        backup = _create_backup(path, inspection.original_bytes or b"")
        _atomic_write_document(
            path,
            document,
            inspection.original_bytes or b"",
            before_publish=before_publish,
        )
    else:
        backup = None
        if before_publish is not None:
            before_publish()
        _atomic_create_document(path, document)

    published = path.read_bytes()
    validation = inspect_mcp_configuration(
        path, app_dir, config_path, expected_user_dir=user_dir
    )
    valid = validation.state == McpState.CONFIGURED and _preserves_unrelated(
        inspection.document, validation.document
    )
    if post_validate is not None:
        valid = valid and bool(post_validate(validation))
    if not valid:
        if backup is not None:
            try:
                _rollback(path, backup, published)
            except Exception as exc:
                raise McpConfigurationError(
                    "Repair failed and automatic restoration also failed; the backup remains at "
                    f"{backup}: {type(exc).__name__}: {exc}"
                ) from exc
            raise McpConfigurationError(
                "Repair failed. Previous MCP configuration restored."
            )
        path.unlink(missing_ok=True)
        raise McpConfigurationError(
            "MCP creation failed validation; the newly created file was removed."
        )
    return McpChangeResult(
        McpState.CONFIGURED,
        path,
        True,
        "Memory Matrix MCP configuration completed successfully.",
        backup_path=backup,
    )


def ensure_fresh_install_mcp(
    mcp_path: Path,
    app_dir: Path,
    config_path: Path,
    *,
    expected_user_dir: Path | None = None,
) -> McpChangeResult:
    path, user_dir = _validated_target(mcp_path, expected_user_dir)
    inspection = inspect_mcp_configuration(
        path, app_dir, config_path, expected_user_dir=user_dir
    )
    if inspection.state == McpState.FILE_ABSENT:
        return configure_or_repair_mcp(
            path, app_dir, config_path, expected_user_dir=user_dir
        )
    messages = {
        McpState.CONFIGURED: "Memory Matrix MCP is already configured; existing mcp.json was not rewritten.",
        McpState.NEEDS_CONFIGURATION: "Existing shared mcp.json needs explicit Memory Matrix configuration and was not changed.",
        McpState.NEEDS_REPAIR: "Existing Memory Matrix MCP entry needs explicit repair and was not changed.",
        McpState.FILE_INVALID: "Existing shared mcp.json is invalid and was preserved exactly.",
        McpState.USER_DATA_NOT_FOUND: "LM Studio user data was not found; no MCP file was created.",
    }
    return McpChangeResult(inspection.state, path, False, messages[inspection.state])


def _valid_backup_document(path: Path) -> bool:
    try:
        document = json.loads(path.read_bytes().decode("utf-8-sig"))
    except Exception:
        return False
    return isinstance(document, dict) and (
        "mcpServers" not in document or isinstance(document["mcpServers"], dict)
    )


def latest_valid_backup(mcp_path: Path) -> Path | None:
    candidates = sorted(
        backup_paths(mcp_path),
        key=lambda path: (path.stat().st_mtime_ns, path.name),
        reverse=True,
    )
    return next((path for path in candidates if _valid_backup_document(path)), None)


def restore_previous_mcp_configuration(
    mcp_path: Path,
    *,
    expected_user_dir: Path | None = None,
    confirm: Callable[[str], bool] | None = None,
    backup_path: Path | None = None,
) -> McpChangeResult:
    path, _user_dir = _validated_target(mcp_path, expected_user_dir)
    selected = Path(backup_path) if backup_path is not None else latest_valid_backup(path)
    if (
        selected is None
        or selected not in backup_paths(path)
        or not _valid_backup_document(selected)
    ):
        raise McpConfigurationError(
            "No valid previous Memory Matrix MCP backup is available."
        )
    if confirm is None or not confirm(
        f"Restore previous MCP configuration from {selected.name}?"
    ):
        return McpChangeResult(
            McpState.NEEDS_CONFIGURATION,
            path,
            False,
            "Previous MCP configuration was not restored.",
            cancelled=True,
        )
    try:
        current = path.read_bytes()
    except FileNotFoundError:
        current = None
    restore_bytes = selected.read_bytes()
    current_backup = _create_backup(path, current) if current is not None else None
    if current is None:
        document = json.loads(restore_bytes.decode("utf-8-sig"))
        _atomic_create_document(path, document)
        generated = path.read_bytes()
        if generated != restore_bytes:
            _replace_with_exact_bytes(path, restore_bytes, generated)
    else:
        _replace_with_exact_bytes(path, restore_bytes, current)
    if path.read_bytes() != restore_bytes or not _valid_backup_document(path):
        if current_backup is not None:
            _rollback(path, current_backup, path.read_bytes())
        raise McpConfigurationError(
            "Previous MCP configuration restore validation failed."
        )
    return McpChangeResult(
        McpState.NEEDS_CONFIGURATION,
        path,
        True,
        "Previous MCP configuration restored successfully.",
        backup_path=current_backup,
    )
