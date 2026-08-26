# Changelog

## Unreleased

- RC7 adds conservative MCP detection, safe absent-file creation, explicit backed-up repair, atomic publication, automatic rollback, restore, tray status/action integration, and ordinary-user onboarding guidance
- Established in-place upgrade as a permanent release gate alongside fresh installation
- Added regression protection that preserves every existing valid configuration value, custom path, unknown extension field, SQLite/source state, and semantic generation when no migration is required
- Added monotonic installer upgrade metadata and unsupported-downgrade refusal while retaining the stable application identity and prior custom installation directory

## 1.0.0-rc5 — 2026-08-23

- Fresh standalone installation now verifies the per-user config, derived paths, source availability, and authoritative MCP sidecar before Setup can report success
- Configuration Check and Maintenance status display the resolved LM Studio source path, discovered conversation count, source timestamps, and prominent zero-chat diagnostics
- Manual reconciliation reports scanned, updated, removed, failed, final conversation, and final chunk totals
- A second normal launcher invocation routes to lock-safe maintenance when the resident already owns writer state
- Strict MCP validation and installed production-server tests cover wrong runtime/script paths and quoted or malformed configuration environments
- Synthetic lifecycle coverage exercises initialization through KEEP/reinstall and canonical DELETE while source hashes remain unchanged

## 1.0.0-rc4 — 2026-08-23

- One authoritative installed MCP entry supplies the bundled runtime, script, working directory, and per-user configuration environment
- Configuration Check distinguishes absent, valid, and obsolete/invalid MCP entries and writes its sidecar atomically
- Maintenance status no longer reports a nonexistent snippet as written
- Normal startup offers a non-consuming F2 maintenance escape before resident mode
- Installed-topology MCP retrieval and missing-environment regression are exercised through the production stdio server
- Installed portable self-test remains isolated and is run twice during release staging

## 1.0.0-rc3 — 2026-08-23

- Dedicated installed maintenance menu for status, reconciliation, and canonical reset
- Portable self-test no longer requires installed or application-directory configuration
- Installed launcher and username paths with spaces verified at the real Windows shell boundary
- Normal Start Menu and optional desktop shortcuts continue to launch resident mode directly

## 0.1.0 — 2026-08-22

Initial GitHub-ready prototype.

- Resident LM Studio conversation ingestion
- SQLite + FTS5 memory store
- Nomic embeddings through LM Studio
- FAISS semantic retrieval
- Hybrid search
- FastMCP `search_memory` integration
- LM Studio preset workflow for automatic cross-thread recall
- Windows setup/start launchers
- Separate GGUF sideloader utility
