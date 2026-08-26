# Memory Matrix Upgrade Contract

Every Memory Matrix release must support both a fresh installation and an in-place upgrade from the previous compatible release. A functioning installation must not need to be uninstalled first.

## Ownership boundary

Installer-owned application files may be replaced during an upgrade. User and persistent state must be retained by default, including:

- `config.json` and every valid user-selected value in it
- user-selected source and derived-data paths
- SQLite memory, source tracking, and schema state
- FAISS generations, ID maps, and the active manifest
- logs and generated MCP sidecar where applicable
- the existing LM Studio MCP entry when it remains valid
- original LM Studio conversations

A new fresh-install default is never a reason to overwrite an existing valid value. Unknown user-created configuration fields are preserved. Configuration may change only through a specific, versioned migration that establishes why the old value is invalid.

## Compatible upgrade behavior

- Keep the stable Inno Setup `AppId`.
- Reuse the prior installation directory, including a custom path containing spaces.
- Refuse to replace application files while a resident or another writer owns derived state.
- Replace only installer-owned binaries, runtime files, scripts, launchers, and documentation.
- Run existing schema migration logic under the global writer lock.
- Never reset configuration or derived data as an upgrade shortcut.
- Leave a valid LM Studio MCP entry unchanged. If a future launch contract requires an MCP migration, back up `mcp.json`, change only `mcpServers.memory-matrix`, and preserve unrelated entries.

## Migrations

Format changes require an explicit forward migration with old-version detection, validation, failure reporting, and rollback safety. A non-trivially reversible migration must back up the affected persistent state before committing. Failure must not silently create a new empty configuration or database.

The installer records a monotonic upgrade rank. An installer with a lower rank than the installed release must stop rather than attempt an unsupported downgrade. Increasing the release version requires increasing that rank.

## Release acceptance gate

A release is incomplete until both paths pass on a disposable Windows 11 x64 machine with synthetic conversations:

1. Fresh install → initialize → configuration check → MCP setup → ingest/search → resident/tray → self-test → uninstall.
2. Install previous release N → configure custom values and ingest synthetic data → install N+1 over N without uninstall → verify exact configuration preservation, source/derived state, MCP, retrieval, resident/tray, self-test, and uninstall.

The upgrade case must include a custom installation path and Windows user path containing spaces. Record configuration bytes, source hashes, SQLite generation/source metadata, and semantic artifact hashes before and after. If a migration intentionally changes an artifact, validate the migrated content instead of requiring an unchanged hash.
