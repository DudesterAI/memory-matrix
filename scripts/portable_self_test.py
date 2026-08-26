from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
for entry in (str(ROOT), str(TESTS), str(ROOT / "scripts")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

# This regression module installs deterministic in-process FAISS and HTTP
# stand-ins before importing production modules.  The portable test therefore
# needs no network, embedding endpoint, model, or third-party FAISS runtime.
from tests.test_sqlite_faiss_consistency_regression import common  # noqa: E402

import derived_reset  # noqa: E402


MISSING = ("missing",)


STAGES = (
    (
        "SQLite / FTS5 initialization",
        ("tests.test_schema.SchemaIsolationTest.test_schema_initialization_uses_temporary_database",),
    ),
    (
        "Initial ingestion",
        ("tests.test_portable_workflow.PortableWorkflowTest.test_initial_ingestion_is_lexically_retrievable",),
    ),
    (
        "Cross-thread retrieval",
        ("tests.test_portable_workflow.PortableWorkflowTest.test_cross_thread_retrieval_uses_semantic_control_flow",),
    ),
    (
        "Edit / re-ingestion consistency",
        ("tests.test_sqlite_faiss_consistency_regression.SQLiteFaissConsistencyRegressionTest.test_stale_vector_must_not_resolve_through_a_reused_sqlite_id",),
    ),
    (
        "Failed ingestion retry",
        ("tests.test_failed_ingest_retry.FailedIngestRetryRegressionTest.test_failed_file_remains_pending_until_a_later_poll_succeeds",),
    ),
    (
        "Restart-boundary retry",
        ("tests.test_restart_reconciliation.RestartReconciliationRegressionTest.test_pending_failed_version_survives_resident_restart",),
    ),
    (
        "Live delete reconciliation",
        ("tests.test_removed_conversation_reconciliation.RemovedConversationReconciliationRegressionTest.test_deleted_source_is_removed_from_derived_memory",),
    ),
    (
        "Offline delete reconciliation",
        ("tests.test_restart_reconciliation.RestartReconciliationRegressionTest.test_deletion_while_stopped_is_reconciled_at_startup",),
    ),
    (
        "Live rename reconciliation",
        ("tests.test_removed_conversation_reconciliation.RemovedConversationReconciliationRegressionTest.test_renamed_source_reconciles_old_path_before_ingesting_new_path",),
    ),
    (
        "Offline rename reconciliation",
        ("tests.test_restart_reconciliation.RestartReconciliationRegressionTest.test_rename_while_stopped_reconciles_old_path_before_new_path",),
    ),
    (
        "Unavailable source preservation",
        ("tests.test_restart_reconciliation.RestartReconciliationRegressionTest.test_unavailable_source_directory_preserves_memory_and_retries",),
    ),
    (
        "Single resident / global writer lock",
        (
            "tests.test_single_resident.SingleResidentRegressionTest.test_second_process_cannot_enter_resident_mode_concurrently",
            "tests.test_global_writer_lock.GlobalWriterLockRegressionTest.test_resident_blocks_one_time_ingest_then_ingest_succeeds_after_release",
        ),
    ),
    (
        "Installed Windows path quoting",
        (
            "tests.test_installed_launcher_quoting.InstalledLauncherQuotingRegressionTest.test_synthetic_installed_runtime_is_not_a_reparse_point",
            "tests.test_installed_launcher_quoting.InstalledLauncherQuotingRegressionTest.test_configuration_check_preserves_each_argument_with_spaced_paths",
            "tests.test_installed_launcher_quoting.InstalledLauncherQuotingRegressionTest.test_other_installed_launchers_accept_spaced_install_paths",
        ),
    ),
    (
        "Safe LM Studio MCP onboarding",
        (
            "tests.test_rc7_mcp_configuration.Rc7McpConfigurationRegressionTest.test_explicit_repair_merges_only_memory_matrix_and_creates_exact_backup",
            "tests.test_rc7_mcp_configuration.Rc7McpConfigurationRegressionTest.test_post_write_validation_failure_rolls_back_byte_for_byte",
            "tests.test_rc7_mcp_configuration.Rc7InstalledOnboardingRegressionTest.test_fresh_installer_initialization_creates_and_reports_shared_mcp",
        ),
    ),
    (
        "Read during writer ownership",
        ("tests.test_global_writer_lock.GlobalWriterLockRegressionTest.test_mcp_retrieval_remains_available_while_writer_is_owned",),
    ),
    (
        "Corrupt / missing semantic fallback",
        (
            "tests.test_consistency_generation.ConsistencyGenerationTest.test_missing_or_corrupt_id_map_uses_lexical_fallback",
            "tests.test_consistency_generation.ConsistencyGenerationTest.test_missing_or_corrupt_faiss_file_uses_lexical_fallback",
        ),
    ),
    (
        "Complete derived-data reset",
        (
            "tests.test_complete_reset.CompleteDerivedMemoryResetRegressionTest.test_confirmed_reset_removes_every_historical_derived_artifact",
            "tests.test_cli_complete_reset.CliCompleteResetRegressionTest.test_cli_reset_removes_all_recognized_derived_artifacts_and_preserves_neighbors",
        ),
    ),
    (
        "Clean rebuild after reset",
        ("tests.test_portable_workflow.PortableWorkflowTest.test_clean_rebuild_after_reset_restores_retrieval",),
    ),
)


class IsolationError(RuntimeError):
    pass


def _resolved(path) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def _require_inside(root: Path, path, label: str) -> Path:
    resolved = _resolved(path)
    if not resolved.is_relative_to(root):
        raise IsolationError(f"{label} escapes temporary root: {resolved}")
    return resolved


def _validate_reset_config(root: Path, cfg) -> None:
    for key in (
        "conversation_dir",
        "db_path",
        "faiss_index_path",
        "faiss_ids_path",
        "faiss_manifest_path",
    ):
        _require_inside(root, cfg[key], key)
    database = _require_inside(root, cfg["db_path"], "db_path")
    _require_inside(root, database.parent / "resident.lock", "writer lock")


def _path_state(path: Path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return MISSING
    return ("present", stat.st_size, stat.st_mtime_ns, stat.st_mode)


def _live_candidates(cfg):
    paths = set(derived_reset._derived_memory_targets(cfg))
    database = Path(cfg["db_path"])
    paths.add(database.parent / "resident.lock")
    return {path.resolve(strict=False) for path in paths}


def _snapshot(paths):
    return {path: _path_state(path) for path in paths}


def _compare_live_state(before_paths, before_state, after_paths, after_state):
    changes = []
    for path in sorted(before_paths | after_paths, key=lambda value: str(value).lower()):
        old = before_state.get(path, MISSING)
        new = after_state.get(path, MISSING)
        if old != new:
            changes.append(f"{path}: {old} -> {new}")
    if changes:
        raise IsolationError("configured live derived state changed: " + "; ".join(changes))


def _installed_config_path() -> Path | None:
    configured = os.environ.get("MEMORY_MATRIX_CONFIG_PATH")
    if configured:
        return Path(configured).expanduser().resolve(strict=False)
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return None
    return (Path(local_app_data) / "Memory Matrix" / "config.json").resolve(
        strict=False
    )


def _load_live_config_read_only() -> tuple[dict | None, str]:
    """Read only installed derived-path metadata; never require it for isolation."""
    config_path = _installed_config_path()
    if config_path is None or not config_path.is_file():
        return None, "No installed user configuration found; this is acceptable."
    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
        for key in ("db_path", "faiss_index_path", "faiss_ids_path"):
            value = Path(os.path.expandvars(cfg[key])).expanduser()
            if not value.is_absolute():
                value = config_path.parent / value
            cfg[key] = str(value.resolve(strict=False))
        manifest = Path(
            os.path.expandvars(
                cfg.get("faiss_manifest_path")
                or str(Path(cfg["faiss_index_path"]).with_suffix(".manifest.json"))
            )
        ).expanduser()
        if not manifest.is_absolute():
            manifest = config_path.parent / manifest
        cfg["faiss_manifest_path"] = str(manifest.resolve(strict=False))
        return cfg, f"Installed derived-state metadata observed read-only: {config_path}"
    except Exception as exc:
        return None, (
            "Installed configuration could not be inspected read-only; "
            f"isolated testing will continue ({type(exc).__name__}: {exc})."
        )


def _safe_config(root: Path) -> Path:
    conversations = root / "guard-conversations"
    conversations.mkdir()
    config_path = root / "guard-config.json"
    config_path.write_text(
        json.dumps(
            {
                "conversation_dir": str(conversations),
                "db_path": str(root / "guard-data" / "memory.db"),
                "faiss_index_path": str(root / "guard-index" / "memory.faiss"),
                "faiss_ids_path": str(root / "guard-index" / "chunk_ids.json"),
                "faiss_manifest_path": str(
                    root / "guard-index" / "memory.manifest.json"
                ),
                "lmstudio_embeddings_url": "http://127.0.0.1:1/unused",
                "embedding_model": "portable-deterministic-stub",
            }
        ),
        encoding="utf-8",
    )
    return config_path


def _run_stage(name: str, test_names) -> tuple[bool, str]:
    suite = unittest.defaultTestLoader.loadTestsFromNames(test_names)
    detail = io.StringIO()
    with redirect_stdout(detail), redirect_stderr(detail):
        result = unittest.TextTestRunner(
            stream=detail, verbosity=0, failfast=True
        ).run(suite)
    if result.wasSuccessful():
        return True, ""
    lines = detail.getvalue().strip().splitlines()
    return False, "\n".join(lines[-30:])


def main() -> int:
    print("Memory Matrix Portable Self-Test\n")
    original_config_path = common.CONFIG_PATH
    original_tempdir = tempfile.tempdir
    original_cwd = Path.cwd()
    live_cfg = None
    before_paths = set()
    before_state = {}
    temporary_directory = None
    passed = True

    try:
        temporary_directory = tempfile.TemporaryDirectory(
            prefix="memory-matrix-portable-self-test-"
        )
        temporary_root = Path(temporary_directory.name).resolve()
        print(f"[PASS] Temporary workspace created: {temporary_root}")

        live_cfg, live_diagnostic = _load_live_config_read_only()
        print(f"[INFO] {live_diagnostic}")
        if live_cfg is not None:
            before_paths = _live_candidates(live_cfg)
            before_state = _snapshot(before_paths)

        safe_config = _safe_config(temporary_root)
        _validate_reset_config(temporary_root, json.loads(safe_config.read_text()))
        common.CONFIG_PATH = safe_config
        tempfile.tempdir = str(temporary_root)
        os.chdir(temporary_root)

        real_reset = derived_reset.reset_derived_memory

        def guarded_reset(cfg, *args, **kwargs):
            _validate_reset_config(temporary_root, cfg)
            return real_reset(cfg, *args, **kwargs)

        print("[PASS] Isolation guard active")
        print(
            "[INFO] Semantic checks use deterministic local embeddings; "
            "they validate semantic control flow, not model quality."
        )
        with mock.patch.object(
            derived_reset, "reset_derived_memory", side_effect=guarded_reset
        ):
            for stage_name, test_names in STAGES:
                stage_ok, diagnostic = _run_stage(stage_name, test_names)
                if not stage_ok:
                    print(f"[FAIL] {stage_name}")
                    if diagnostic:
                        print(diagnostic)
                    passed = False
                    break
                print(f"[PASS] {stage_name}")
    except Exception as exc:
        print(f"[FAIL] Isolation or self-test setup: {type(exc).__name__}: {exc}")
        passed = False
    finally:
        common.CONFIG_PATH = original_config_path
        tempfile.tempdir = original_tempdir
        os.chdir(original_cwd)
        if live_cfg is not None:
            try:
                after_paths = _live_candidates(live_cfg)
                after_state = _snapshot(after_paths)
                _compare_live_state(before_paths, before_state, after_paths, after_state)
                print("[PASS] Configured live derived state unchanged")
            except Exception as exc:
                print(f"[FAIL] Live-state verification: {type(exc).__name__}: {exc}")
                passed = False
        else:
            print("[PASS] No installed live derived state was required")
        if temporary_directory is not None:
            try:
                temporary_directory.cleanup()
                print("[PASS] Temporary workspace cleaned")
            except Exception as exc:
                print(f"[FAIL] Temporary cleanup: {type(exc).__name__}: {exc}")
                passed = False

    print(f"\nSELF-TEST RESULT: {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
