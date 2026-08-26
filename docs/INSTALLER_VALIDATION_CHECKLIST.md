# Memory Matrix Installer Validation Checklist

Use only a disposable Windows 11 x64 VM and synthetic LM Studio-style conversations. Record source-file SHA-256 values before and after every destructive scenario.

## Fresh install

- [ ] Install to `%LOCALAPPDATA%\Programs\Memory Matrix`.
- [ ] Repeat using a custom path containing spaces.
- [ ] Confirm Windows Add/Remove Programs lists Memory Matrix.
- [ ] Confirm installation succeeds without system Python, `py`, pip, or Internet access.
- [ ] Confirm post-install initialization verifies the per-user config, derived directories, source availability, and exact MCP sidecar; force a verification error and confirm Setup reports failure.
- [ ] Confirm the primary Start Menu launcher displays the brain icon and starts one hidden resident without leaving a console/taskbar window.
- [ ] Confirm right-click exposes status, reconcile, data folder, self-test, maintenance, restart, stop, and quit; double-click opens configuration status.
- [ ] Confirm double-click and **Status / Configuration Check** open a visible result window that remains until acknowledged.
- [ ] Confirm reconciliation and self-test open visible result windows that remain until acknowledged, and maintenance remains visibly interactive until exit.
- [ ] While the tray and resident are active, launch **Memory Matrix** again and confirm no second tray or resident starts.
- [ ] Confirm Stop leaves the tray open, Restart restores the resident, and Quit removes both resident and tray without deleting memory.
- [ ] Confirm **Memory Matrix Maintenance** exposes only status, reconcile, reset, and exit.
- [ ] Run the installed portable self-test twice and obtain `SELF-TEST RESULT: PASS` both times.
- [ ] Remove/rename any application-directory `config.json` and confirm self-test still passes.
- [ ] Repeat with no `%LOCALAPPDATA%\Memory Matrix\config.json` and confirm self-test still passes.

## Live-data safety

- [ ] Point a test configuration only at synthetic conversations.
- [ ] Confirm installer and first-run initialization do not change source hashes.
- [ ] Confirm resident reconciliation never writes, renames, or deletes source files.

## MCP

- [ ] With an initialized LM Studio user directory and no `mcp.json`, confirm first initialization creates and validates the canonical file without a backup.
- [ ] With a valid existing Memory Matrix entry, confirm initialization and repeated repair validation preserve the shared file byte-for-byte and create no backup.
- [ ] With an empty/shared file, unrelated servers, unknown top-level fields, and a stale Memory Matrix entry, confirm status is actionable but initialization makes no silent change.
- [ ] Use **Configure / Repair MCP**, review the proposed paths, explicitly approve, and confirm a timestamped byte-for-byte backup is created before the atomic merge.
- [ ] Confirm wrong command, args, `cwd`, environment, and configuration path all report **Needs Repair**.
- [ ] Confirm malformed JSON is reported **Invalid**, remains byte-for-byte unchanged, and is never recreated from scratch.
- [ ] Simulate a concurrent external write, permission denial, and post-write validation failure; confirm no partial file remains and the latter restores the original byte-for-byte.
- [ ] Confirm **Restore Previous MCP Configuration** requires confirmation, restores the selected valid backup, validates it, and preserves the backup.
- [ ] Confirm all unrelated servers, top-level fields, server fields, Unicode paths, and paths containing spaces survive repair.
- [ ] Confirm `mcp-memory-matrix.json` contains the bundled runtime, installed server script, installed `cwd`, and per-user `MEMORY_MATRIX_CONFIG_PATH`.
- [ ] Launch the bundled runtime and production MCP server with that exact entry; list `search_memory` and retrieve a synthetic indexed memory.
- [ ] Remove `MEMORY_MATRIX_CONFIG_PATH` and confirm the integration test reproduces the application-directory `config.json` failure.
- [ ] Confirm obsolete `.venv`, missing-env, wrong-cwd, and wrong-config entries are reported as invalid.
- [ ] Confirm wrong runtime, wrong script, quoted/malformed env values, and obsolete prototype paths are reported as invalid.
- [ ] Merge it into an MCP file containing unrelated servers.
- [ ] Confirm unrelated entries survive byte-for-byte apart from the intentional merge.
- [ ] Confirm LM Studio starts MCP; the Memory Matrix launcher does not start a duplicate MCP process.

## Resident, retrieval, and reset

- [ ] Confirm a second resident and alternate writer are rejected without derived-state changes.
- [ ] Confirm MCP retrieval works while writer ownership exists.
- [ ] Confirm corrupt semantic artifacts cause lexical fallback.
- [ ] Confirm reset removes all recognized artifacts while decoys and source hashes survive.
- [ ] Hold the writer lock and confirm maintenance reconciliation exits without mutation.
- [ ] Confirm maintenance status does not change SQLite, manifest, index, ID-map, or lock files.
- [ ] Confirm status reports the exact source path, source file count, and timestamps; confirm zero files produces a prominent warning.
- [ ] Confirm reconcile reports scanned, updated, removed, failed, final conversation, and final chunk counts.

## Uninstall — keep data

- [ ] Create synthetic derived memory and uninstall with **Keep**.
- [ ] Confirm application/runtime/shortcuts are removed.
- [ ] Confirm configuration and derived memory remain.
- [ ] Confirm source hashes remain unchanged.
- [ ] Reinstall and confirm retained state is discovered and migrated safely.

## Uninstall — delete data

- [ ] Create multiple generations, legacy artifacts, temporary artifacts, and decoys.
- [ ] Uninstall with **Delete**.
- [ ] Confirm the canonical reset removes all recognized derived artifacts and configuration.
- [ ] Confirm decoys and source hashes remain unchanged.
- [ ] Simulate a locked artifact and confirm uninstall aborts with a clear failure.

## Upgrade

- [ ] Install version N and create synthetic derived memory.
- [ ] Change every supported configuration value from its installer default, including source, SQLite, semantic-index, ID-map, manifest, endpoint, model, polling, chunking, weighting, and result-count values; add an unknown user extension field.
- [ ] Record the exact `config.json` bytes, source hashes, SQLite memory generation/source rows, and semantic-generation artifact hashes.
- [ ] Leave the resident running and confirm upgrade refuses safely.
- [ ] Close the resident and install version N+1 directly over N using the same AppId, without uninstalling first.
- [ ] Confirm the installer defaults to the existing custom installation directory, including when it contains spaces.
- [ ] Confirm every valid configuration value and unknown extension field survives exactly; a changed N+1 fresh-install default must not replace any existing valid N value.
- [ ] Confirm `config.json` remains byte-for-byte unchanged when no migration is required.
- [ ] Confirm source tracking, SQLite memory generation/content, and published semantic artifacts survive unchanged when no migration is required.
- [ ] Confirm schema migration and retrieval succeed.
- [ ] Confirm the valid Memory Matrix MCP entry and all unrelated MCP servers survive unchanged.
- [ ] Confirm no duplicate startup or resident behavior exists.
- [ ] Confirm an installer with a lower upgrade rank refuses an unsupported downgrade before replacing files.
- [ ] Run configuration check, retrieval, resident/tray operation, self-test, and uninstall after the in-place upgrade.

## Synthetic installed lifecycle

- [ ] In one isolated run, exercise initialization, check, MCP sidecar, resident ingest, retrieval, self-test, maintenance status, uninstall KEEP, reinstall with retained state, and uninstall DELETE.
- [ ] Confirm source hashes and unrelated neighboring files survive the entire lifecycle.
