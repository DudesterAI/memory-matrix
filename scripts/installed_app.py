from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

import requests

import common
import derived_reset
from installed_mcp import (
    McpConfigurationError,
    McpState,
    backup_paths,
    configure_or_repair_mcp,
    ensure_fresh_install_mcp,
    inspect_lm_studio_mcp,
    inspect_mcp_configuration,
    installed_mcp_document,
    installed_mcp_entry,
    latest_valid_backup,
    lm_studio_mcp_path,
    lm_studio_user_dir,
    restore_previous_mcp_configuration,
    write_installed_mcp_snippet,
)
from source_discovery import (
    SourceDirectoryUnavailable,
    conversation_snapshot,
    source_timestamp_range,
)
from writer_lock import acquire_writer_lock, release_writer_lock
from tray_ipc import request_tray_stop, tray_lock_is_owned


APP_DATA_NAME = "Memory Matrix"
DEFAULT_EMBEDDING_MODEL = "text-embedding-nomic-embed-text-v1.5"


def _atomic_json(path: Path, document) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(document, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def _default_config(config_path: Path) -> dict:
    app_data = config_path.parent
    return {
        "conversation_dir": str(
            Path(os.environ.get("USERPROFILE", Path.home()))
            / ".lmstudio"
            / "conversations"
        ),
        "db_path": str(app_data / "data" / "memory.db"),
        "faiss_index_path": str(app_data / "index" / "memory.faiss"),
        "faiss_ids_path": str(app_data / "index" / "chunk_ids.json"),
        "faiss_manifest_path": str(app_data / "index" / "memory.manifest.json"),
        "lmstudio_embeddings_url": "http://127.0.0.1:1234/v1/embeddings",
        "embedding_model": DEFAULT_EMBEDDING_MODEL,
        "poll_seconds": 5,
        "chunk_chars": 1800,
        "chunk_overlap": 200,
        "hybrid_semantic_weight": 0.7,
        "hybrid_keyword_weight": 0.3,
        "default_top_k": 8,
    }


def _load_existing_config(config_path: Path) -> dict:
    document = json.loads(config_path.read_text(encoding="utf-8"))
    required = {
        "conversation_dir",
        "db_path",
        "faiss_index_path",
        "faiss_ids_path",
        "lmstudio_embeddings_url",
        "embedding_model",
    }
    missing = sorted(required - set(document))
    if missing:
        raise RuntimeError(
            "Existing configuration was preserved but is incomplete; missing: "
            + ", ".join(missing)
        )
    return document


def _mcp_document(app_dir: Path, config_path: Path) -> dict:
    return installed_mcp_document(app_dir, config_path)


def _write_mcp_snippet(app_dir: Path, config_path: Path) -> Path:
    return write_installed_mcp_snippet(app_dir, config_path)


def _lm_studio_candidates():
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    program_files = Path(os.environ.get("ProgramFiles", ""))
    return (
        local / "Programs" / "LM Studio" / "LM Studio.exe",
        local / "LM Studio" / "LM Studio.exe",
        program_files / "LM Studio" / "LM Studio.exe",
    )


def _ensure_user_directories(cfg: dict, config_path: Path) -> None:
    for key in (
        "db_path",
        "faiss_index_path",
        "faiss_ids_path",
        "faiss_manifest_path",
    ):
        Path(cfg[key]).parent.mkdir(parents=True, exist_ok=True)
    (config_path.parent / "logs").mkdir(parents=True, exist_ok=True)


def _derived_counts_read_only(cfg: dict) -> tuple[int, int] | None:
    database = Path(cfg["db_path"])
    if not database.is_file():
        return (0, 0)
    connection = None
    try:
        connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
        connection.execute("PRAGMA query_only=ON")
        conversations = connection.execute(
            "SELECT COUNT(DISTINCT conversation_id) FROM chunks"
        ).fetchone()[0]
        chunks = connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        return int(conversations), int(chunks)
    except (OSError, sqlite3.Error):
        return None
    finally:
        if connection is not None:
            connection.close()


def report_source_discovery(cfg: dict) -> dict[str, tuple[int, int]] | None:
    conversations = Path(cfg["conversation_dir"])
    print(f"LM Studio conversations path: {conversations}")
    try:
        current = conversation_snapshot(conversations)
    except SourceDirectoryUnavailable as exc:
        print(f"[WARN] Conversation directory unavailable: {exc}")
        print("Conversation files discovered: unavailable")
        return None

    print(f"[PASS] Conversation directory available: {conversations}")
    print(f"Conversation files discovered: {len(current)}")
    oldest, newest = source_timestamp_range(current)
    if oldest is not None:
        print(f"Oldest source timestamp: {oldest}")
        print(f"Newest source timestamp: {newest}")
    if not current:
        print("WARNING: No LM Studio conversation files were found at the configured path.")
        counts = _derived_counts_read_only(cfg)
        if counts is not None and counts[1] > 0:
            print(
                "WARNING: Existing derived memory is present while the source store is empty; "
                "the source path may be incorrect."
            )
        else:
            print(
                "This can be a valid empty conversation store if LM Studio has no saved chats; "
                "otherwise verify the configured source path."
            )
    return current


def verify_initialization(app_dir: Path, config_path: Path) -> None:
    cfg = _load_existing_config(config_path)
    common.CONFIG_PATH = config_path
    common.load_config()

    required_files = (
        app_dir / "runtime" / "python.exe",
        app_dir / "scripts" / "mcp_server.py",
        Path(cfg["db_path"]),
        config_path.parent / "mcp-memory-matrix.json",
    )
    missing_files = [str(path) for path in required_files if not path.is_file()]
    required_directories = {
        Path(cfg["db_path"]).parent,
        Path(cfg["faiss_index_path"]).parent,
        Path(cfg["faiss_ids_path"]).parent,
        Path(cfg["faiss_manifest_path"]).parent,
        config_path.parent / "logs",
    }
    missing_directories = [
        str(path) for path in required_directories if not path.is_dir()
    ]
    if missing_files or missing_directories:
        details = missing_files + missing_directories
        raise RuntimeError("installed initialization is incomplete: " + "; ".join(details))

    snippet = config_path.parent / "mcp-memory-matrix.json"
    actual_snippet = json.loads(snippet.read_text(encoding="utf-8"))
    expected_snippet = installed_mcp_document(app_dir, config_path)
    if actual_snippet != expected_snippet:
        raise RuntimeError("generated MCP sidecar does not match the installed configuration")

    report_source_discovery(cfg)
    print(f"Verified configuration: {config_path}")
    print(f"Verified SQLite path: {cfg['db_path']}")
    print(f"Verified semantic index directory: {Path(cfg['faiss_index_path']).parent}")
    print("Installed initialization verification: PASS")


def initialize(app_dir: Path, config_path: Path) -> int:
    if config_path.exists():
        document = _load_existing_config(config_path)
        print(f"Existing configuration preserved: {config_path}")
    else:
        document = _default_config(config_path)
        _ensure_user_directories(document, config_path)
        _atomic_json(config_path, document)
        print(f"Configuration created: {config_path}")

    _ensure_user_directories(document, config_path)
    common.CONFIG_PATH = config_path
    common.ensure_schema()
    snippet = _write_mcp_snippet(app_dir, config_path)
    print(f"MCP snippet written: {snippet}")
    mcp_path = lm_studio_mcp_path()
    mcp_result = ensure_fresh_install_mcp(
        mcp_path,
        app_dir,
        config_path,
        expected_user_dir=lm_studio_user_dir(),
    )
    print(f"LM Studio MCP path: {mcp_path}")
    if mcp_result.state == McpState.CONFIGURED:
        print("Memory Matrix MCP: CONFIGURED")
    else:
        print(f"Memory Matrix MCP: {mcp_result.state.value}")
        print(mcp_result.message)
        if mcp_result.state in {
            McpState.NEEDS_CONFIGURATION,
            McpState.NEEDS_REPAIR,
        }:
            print("Use tray menu -> Configure / Repair MCP.")
    if not any(path.is_file() for path in _lm_studio_candidates()):
        print("LM Studio was not detected. Install it separately before using Memory Matrix.")
    print(f"Required embedding model: {DEFAULT_EMBEDDING_MODEL}")
    verify_initialization(app_dir, config_path)
    return 0


def check(app_dir: Path, config_path: Path, *, write_snippet: bool = True) -> int:
    common.CONFIG_PATH = config_path
    cfg = common.load_config()
    print("Memory Matrix Configuration Check\n")
    lm_studio = next((path for path in _lm_studio_candidates() if path.is_file()), None)
    print("[PASS] LM Studio detected:" if lm_studio else "[INFO] LM Studio not detected:",
          lm_studio or "install LM Studio separately")

    report_source_discovery(cfg)

    endpoint = cfg["lmstudio_embeddings_url"]
    print(f"Configured embedding model: {cfg['embedding_model']}")
    try:
        response = requests.post(
            endpoint,
            json={
                "model": cfg["embedding_model"],
                "input": "Memory Matrix local installation check",
            },
            timeout=5,
        )
        response.raise_for_status()
        payload = response.json()
        if not payload.get("data"):
            raise RuntimeError("embedding response contained no vectors")
        print(f"[PASS] Local embedding endpoint: {endpoint}")
        print("[PASS] Configured embedding model is available through LM Studio.")
    except Exception as exc:
        print(f"[WARN] Local embedding check failed: {exc}")
        print("       Start LM Studio's local API and load the required embedding model.")

    mcp_path = lm_studio_mcp_path()
    inspection = inspect_mcp_configuration(
        mcp_path,
        app_dir,
        config_path,
        expected_user_dir=lm_studio_user_dir(),
    )
    print(f"LM Studio MCP file: {mcp_path}")
    if inspection.state == McpState.CONFIGURED:
        print("[PASS] Memory Matrix MCP: CONFIGURED")
        print("[PASS] MCP configuration status: VALID")
    elif inspection.state == McpState.FILE_ABSENT:
        print("[INFO] Memory Matrix MCP: MCP FILE ABSENT")
        print("[INFO] MCP configuration status: ABSENT")
    elif inspection.state == McpState.NEEDS_CONFIGURATION:
        print("[WARN] Memory Matrix MCP: NEEDS CONFIGURATION")
        print("[INFO] MCP configuration status: ABSENT")
    elif inspection.state == McpState.NEEDS_REPAIR:
        print("[WARN] Memory Matrix MCP: NEEDS REPAIR")
        print("[WARN] MCP configuration status: INVALID")
    elif inspection.state == McpState.USER_DATA_NOT_FOUND:
        print("[WARN] Memory Matrix MCP: Not configured — LM Studio user data not found")
        print("[INFO] MCP configuration status: ABSENT")
    else:
        print("[WARN] Memory Matrix MCP: INVALID")
        print("[WARN] MCP configuration status: INVALID")
    for problem in inspection.problems:
        print(f"       - {problem}")
    if inspection.state != McpState.CONFIGURED:
        if inspection.state == McpState.FILE_INVALID:
            print("       The shared file was preserved. Correct its JSON syntax before repair.")
        elif inspection.state != McpState.USER_DATA_NOT_FOUND:
            print("       Use tray menu -> Configure / Repair MCP.")

    if write_snippet:
        snippet = _write_mcp_snippet(app_dir, config_path)
        print(f"MCP snippet written: {snippet}")
    elif inspection.state != McpState.CONFIGURED:
        print("Expected MCP configuration:")
        print(json.dumps(installed_mcp_document(app_dir, config_path), indent=2))
    return 0


def _confirm(prompt: str) -> bool:
    response = input(f"{prompt}\nType YES to continue: ").strip()
    return response.casefold() == "yes"


def _print_mcp_intent(app_dir: Path, config_path: Path) -> None:
    entry = installed_mcp_entry(app_dir, config_path)
    print("Memory Matrix intends to set only the 'memory-matrix' MCP entry:")
    print(f"  Command: {entry['command']}")
    print(f"  Server:  {entry['args'][0]}")
    print(f"  Working directory: {entry['cwd']}")
    print(
        "  Configuration: "
        + entry["env"]["MEMORY_MATRIX_CONFIG_PATH"]
    )
    print("All unrelated MCP servers and compatible unknown fields will be preserved.")


def configure_mcp_interactive(app_dir: Path, config_path: Path) -> int:
    user_dir = lm_studio_user_dir()
    mcp_path = lm_studio_mcp_path()
    print("Memory Matrix MCP Configuration / Repair\n")
    print(f"LM Studio MCP file: {mcp_path}")
    inspection = inspect_mcp_configuration(
        mcp_path,
        app_dir,
        config_path,
        expected_user_dir=user_dir,
    )
    print(f"Current state: {inspection.state.value}")
    for problem in inspection.problems:
        print(f"  - {problem}")

    previous = latest_valid_backup(mcp_path) if user_dir.is_dir() else None
    if inspection.state in {McpState.CONFIGURED, McpState.FILE_INVALID}:
        if inspection.state == McpState.CONFIGURED:
            print("Memory Matrix MCP configuration is already valid. No changes required.")
        else:
            print(
                "The shared MCP file is malformed or structurally invalid. Memory Matrix "
                "will not overwrite it or guess at unrelated configuration."
            )
        if previous is None:
            return 0 if inspection.state == McpState.CONFIGURED else 2
        print(f"Most recent valid pre-change backup: {previous}")
        if not _confirm("Restore Previous MCP Configuration?"):
            print("No MCP configuration was changed.")
            return 0 if inspection.state == McpState.CONFIGURED else 2
        result = restore_previous_mcp_configuration(
            mcp_path,
            expected_user_dir=user_dir,
            backup_path=previous,
            confirm=lambda _message: True,
        )
        print(result.message)
        return 0

    if inspection.state == McpState.USER_DATA_NOT_FOUND:
        print(
            "LM Studio user data was not found. Install and start LM Studio once, "
            "then run Configure / Repair MCP again."
        )
        return 2

    _print_mcp_intent(app_dir, config_path)
    result = configure_or_repair_mcp(
        mcp_path,
        app_dir,
        config_path,
        expected_user_dir=user_dir,
        confirm=_confirm,
    )
    print(result.message)
    if result.backup_path is not None:
        print(f"Backup created: {result.backup_path}")
        print("Restore Previous MCP Configuration remains available through this action.")
    return 0 if result.state == McpState.CONFIGURED else 2


def check_writer(config_path: Path) -> int:
    common.CONFIG_PATH = config_path
    cfg = common.load_config()
    ownership = acquire_writer_lock(cfg["db_path"])
    if ownership is None:
        print("Memory Matrix resident or derived-state writer is running.")
        return 2
    release_writer_lock(ownership)
    print("Memory Matrix writer lock is available.")
    return 0


def stop_tray(config_path: Path) -> int:
    if not tray_lock_is_owned(config_path):
        print("Memory Matrix tray controller is not running.")
        return 0
    if request_tray_stop(config_path, wait_seconds=25):
        print("Memory Matrix tray controller and managed resident stopped cleanly.")
        return 0
    print(
        "Memory Matrix tray controller could not stop cleanly. "
        "No application files or derived state were changed."
    )
    return 2


def delete_user_data(config_path: Path) -> int:
    common.CONFIG_PATH = config_path
    cfg = common.load_config()
    ownership = acquire_writer_lock(cfg["db_path"])
    if ownership is None:
        print("Memory Matrix resident or derived-state writer is running.")
        return 2
    try:
        try:
            derived_reset.reset_derived_memory(cfg, recreate=False)
        except Exception as exc:
            print(f"Complete derived-memory deletion failed: {exc}")
            return 3

        exact_files = (
            config_path,
            config_path.parent / "mcp-memory-matrix.json",
            config_path.parent / "tray-state.json",
            config_path.parent / "tray.lock",
        )
        failures = []
        for path in exact_files:
            try:
                path.unlink()
                print("Deleted:", path)
            except FileNotFoundError:
                pass
            except Exception as exc:
                failures.append(f"{path}: {exc}")
        if failures:
            print("Configuration deletion failed: " + "; ".join(failures))
            return 4

        for directory in (
            Path(cfg["db_path"]).parent,
            Path(cfg["faiss_index_path"]).parent,
            config_path.parent / "logs",
            config_path.parent,
        ):
            try:
                directory.rmdir()
            except (FileNotFoundError, OSError):
                pass
        print("Memory Matrix derived memory and configuration were removed.")
        print("LM Studio source conversations were not touched.")
        return 0
    finally:
        release_writer_lock(ownership)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--config",
        default=os.environ.get(
            "MEMORY_MATRIX_CONFIG_PATH",
            str(Path(os.environ.get("LOCALAPPDATA", Path.home())) / APP_DATA_NAME / "config.json"),
        ),
    )
    parser.add_argument("--app-dir", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument(
        "command",
        choices=(
            "initialize",
            "check",
            "mcp-snippet",
            "configure-mcp",
            "check-writer",
            "stop-tray",
            "delete-user-data",
        ),
    )
    args = parser.parse_args()
    app_dir = Path(args.app_dir).resolve()
    config_path = Path(args.config).resolve()

    try:
        if args.command == "initialize":
            return initialize(app_dir, config_path)
        if args.command == "check":
            return check(app_dir, config_path)
        if args.command == "mcp-snippet":
            print(_write_mcp_snippet(app_dir, config_path))
            return 0
        if args.command == "configure-mcp":
            return configure_mcp_interactive(app_dir, config_path)
        if args.command == "check-writer":
            return check_writer(config_path)
        if args.command == "stop-tray":
            return stop_tray(config_path)
        return delete_user_data(config_path)
    except Exception as exc:
        print(f"Memory Matrix {args.command} failed: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
