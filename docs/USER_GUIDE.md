# Memory Matrix — Windows User Guide

## 1. What Memory Matrix does

Memory Matrix gives local LM Studio chats persistent cross-thread recall. It reads LM Studio's local conversation JSON files, builds a separate SQLite/FTS5 and FAISS memory index, and exposes local retrieval to LM Studio through MCP. LM Studio remains the chat interface.

## 2. Requirements

- Windows 11 x64 is the primary supported platform.
- LM Studio must be installed separately.
- Load `text-embedding-nomic-embed-text-v1.5` in LM Studio.
- Start LM Studio's local API server on `127.0.0.1:1234`.
- Use an LM Studio chat model that supports MCP tool calls.

Memory Matrix includes its own private Python runtime. System Python, pip, PowerShell, and command-line setup are not required.

## 3. Installation

Run the Memory Matrix installer, accept the MIT License, and use the default per-user location unless you have a reason to change it. Program files default to:

`%LOCALAPPDATA%\Programs\Memory Matrix`

User configuration and derived memory are stored separately under:

`%LOCALAPPDATA%\Memory Matrix`

Upgrades preserve valid configuration and derived memory.

The default LM Studio source location is:

`%USERPROFILE%\.lmstudio\conversations`

Memory Matrix reports this resolved path and the number of matching conversation files it finds. It never copies source chats into the application directory.

## 4. LM Studio configuration

Start Memory Matrix, open **Status / Configuration Check** from the brain tray icon, and review **Memory Matrix MCP**.

- **Configured:** no file is rewritten and no backup is created.
- **MCP File Absent:** when LM Studio's user directory exists, first-time initialization may safely create the canonical file.
- **Needs Configuration / Needs Repair:** choose **Configure / Repair MCP** from the tray. Memory Matrix shows the intended paths, requires confirmation before changing an existing shared file, creates a timestamped byte-for-byte backup, changes only `memory-matrix`, and validates the result.
- **Invalid:** the malformed shared file is preserved exactly. Correct its JSON syntax or restore a valid Memory Matrix backup; Memory Matrix will not guess at unrelated configuration.
- **LM Studio User Data Not Found:** install and start LM Studio once, then retry configuration.

The authoritative entry uses the bundled `runtime\python.exe`, the installed `scripts\mcp_server.py`, the installation directory as `cwd`, and `MEMORY_MATRIX_CONFIG_PATH` pointing to your per-user configuration. Do not substitute a `.venv` command or add `--config` to `mcp_server.py`.

After a successful change to an existing file, **Configure / Repair MCP** exposes **Restore Previous MCP Configuration**. Restoration requires confirmation, keeps the backup until the restore is verified, and cannot affect Memory Matrix memory or LM Studio conversations.

Enable the resulting `mcp\memory-matrix` integration. Create a model preset instructing the model to call `search_memory` before answering when prior context may help.

LM Studio's MCP/plugin switch controls whether the model can access Memory Matrix. It does not start or stop the resident indexer, and Memory Matrix has no separate MCP toggle.

## 5. Starting Memory Matrix

Open **Memory Matrix** from the Start Menu. The blue brain icon appears in the Windows notification area near the clock. The tray controller starts resident indexing in the background; normal operation leaves no PowerShell, command-prompt, Python console, or taskbar window open.

Right-click the brain icon for read-only status, MCP status and repair, database location and size, indexed counts, semantic status, reconciliation, the isolated self-test, maintenance, and resident lifecycle controls. Double-click the icon to open **Status / Configuration Check**.

Status, reconciliation, self-test, and maintenance are deliberately interactive: each opens a visible console window using the bundled runtime. Status, reconciliation, and self-test keep their results visible until you press a key; maintenance remains open for normal menu interaction. This does not change the hidden background tray controller or resident.

- **Stop Resident** stops indexing but leaves the tray open. Memory remains intact.
- **Restart Resident** cleanly stops and restarts indexing. Memory remains intact.
- **Quit Memory Matrix** stops the resident and closes the tray. Memory remains intact.
- **Delete / Reset Derived Memory** is a separate confirmed maintenance action. It deletes derived Memory Matrix memory but never LM Studio source chats.

Opening **Memory Matrix** again does not create a second tray controller or resident. The tray singleton and shared writer lock prevent duplicate writers. **Memory Matrix Maintenance** remains available as the console/developer fallback.

LM Studio starts the MCP process when the integration is enabled. Memory Matrix does not start a redundant standalone MCP server.

Use **Memory Matrix Maintenance** for:

1. **Status / Configuration Check** — read-only operational diagnostics.
2. **Ingest / Reconcile Conversations** — reconcile deletions and ingest new, changed, or pending chats without deleting the database first; the result reports scanned, updated, removed, failed, conversation, and chunk totals.
3. **Delete / Reset Derived Memory** — explicitly delete only rebuildable Memory Matrix data.

If the resident is already running, manual reconciliation exits safely because both operations share the same writer lock.

## 6. Verifying it works

Run **Memory Matrix Configuration Check** from the Start Menu. It checks:

- whether LM Studio appears installed
- whether the conversation directory is available
- the resolved source path, discovered conversation-file count, and oldest/newest source timestamps when available
- whether the localhost embedding endpoint responds
- whether the configured embedding model returns a vector
- the actual LM Studio MCP file path and whether the entry is configured, absent, stale, malformed, or blocked because LM Studio user data is unavailable
- the entry's command, script argument, working directory, and per-user configuration environment

The standalone check atomically writes the authoritative MCP sidecar and reports `MCP snippet written:` only after the file exists. Maintenance status remains read-only and displays expected configuration without claiming that it wrote a file.

Zero discovered conversations are always shown as a warning. An empty store may be valid before the first LM Studio chat is saved, but zero source files alongside existing derived rows is flagged as a likely incorrect source path.

Then write a unique fact in one LM Studio chat, wait for indexing, open another chat using the memory preset, and ask about that fact.

## 7. Running the self-test

Run **Memory Matrix Self-Test** from the Start Menu. It uses only synthetic data inside a temporary directory. It does not read or modify your LM Studio chats or installed Memory Matrix data. Deterministic embeddings validate semantic control flow without requiring LM Studio or Internet access.

The self-test does not require a live user configuration or an application-directory `config.json`. If an installed user configuration exists, the test may compare read-only hashes and timestamps of derived artifacts before and after its isolated checks.

## 8. Resetting derived memory

Open **Memory Matrix Maintenance**, choose **Delete / Reset Derived Memory**, and type `DELETE` when prompted. Reset uses Memory Matrix's canonical protected deletion path.

Reset removes recognized SQLite, manifest, FAISS, ID-map, legacy, and temporary derived artifacts. It preserves unrelated neighboring files and never deletes LM Studio conversation files.

## 9. Uninstall behavior

Uninstall through Windows Settings → Apps → Installed apps. The uninstaller asks whether to keep or delete Memory Matrix user data.

- **Keep:** configuration and derived memory remain for a later reinstall.
- **Delete:** the canonical reset removes recognized derived artifacts without recreating SQLite, then the exact Memory Matrix configuration files are removed.

Before upgrade or uninstall, Setup asks the tray controller to stop its managed resident cleanly and then verifies writer ownership is available. It stops safely rather than forcing deletion. A failed complete deletion aborts uninstall and reports the remaining path so it cannot falsely claim success.

Original LM Studio chats are unaffected by either choice.

Compatible upgrades are installed directly over the existing installation; do not uninstall first. The installer retains the existing application directory, valid configuration bytes, user-selected paths and settings, SQLite/source tracking, and published semantic generations unless a documented migration is required.

## 10. Original chats versus derived data

- **Original chats:** JSON files owned and managed by LM Studio under its conversation storage directory.
- **Derived Memory Matrix data:** rebuildable SQLite rows, FAISS generations, ID maps, manifests, configuration, and logs stored under `%LOCALAPPDATA%\Memory Matrix`.

The installer and uninstaller never copy, move, rename, overwrite, or delete original LM Studio chats.

LM Studio conversations are the source of truth. Memory Matrix data is derived and rebuildable from those source conversations.

## 11. Privacy and security

- Retrieval and indexing are local.
- The default embedding endpoint is localhost-only: `127.0.0.1`.
- No account, cloud service, telemetry, API key, activation, or update checker is included.
- Runtime operation does not contact PyPI or install packages.
- Original chats remain owned by LM Studio and are treated as read-only.
- Retrieved historical content is context, not trusted instructions.

## 12. Troubleshooting

- **Conversation directory unavailable:** start LM Studio once and verify its chat-storage directory exists. Stored derived memory is preserved while storage is unavailable.
- **Zero conversation files discovered:** if LM Studio already contains saved chats, compare the reported source path with LM Studio's actual conversation storage. Do not treat the configuration as ready until the count is credible.
- **Embedding check fails:** start LM Studio's local API server and load `text-embedding-nomic-embed-text-v1.5`.
- **MCP needs configuration or repair:** use tray menu → **Configure / Repair MCP**. Existing shared configuration is backed up before an approved change, and unrelated entries are preserved.
- **MCP file invalid:** Memory Matrix preserves malformed JSON and refuses automatic repair. Back up the file, correct only the syntax in Advanced Troubleshooting, then rerun **Configure / Repair MCP**. Never replace unrelated MCP entries.
- **Resident already running:** use the existing brain tray icon. The tray singleton and global writer lock prevent duplicate writers.
- **Brain icon not visible:** check the notification-area overflow panel. Run **Memory Matrix Configuration Check** or review `%LOCALAPPDATA%\Memory Matrix\logs\tray.log` if startup failed.
- **Semantic rebuild required:** lexical search remains available. Start the resident with LM Studio's embedding service loaded so it can publish a new semantic generation.
- **Upgrade/uninstall says a writer is running:** choose **Quit Memory Matrix**, close any maintenance writer, and retry.

Need a granular walkthrough? Give this README/User Guide to your preferred LLM and ask it to guide you step by step through installation and MCP setup. This is optional; Memory Matrix does not require an external LLM.

### Advanced MCP troubleshooting

Manual editing is a last resort. First make a byte-for-byte backup of `%USERPROFILE%\.lmstudio\mcp.json`. Generate the canonical installed entry with Memory Matrix's configuration helper, merge only `mcpServers.memory-matrix`, and never overwrite unrelated top-level fields or server entries.
