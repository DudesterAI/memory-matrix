# Security and Privacy

Memory Matrix is designed for local operation.

## Source vs derived data

Source LM Studio chats remain in LM Studio's conversation directory.

Derived memory is stored under this project, primarily:

- `data/memory.db`
- `index/memory.faiss`
- `index/chunk_ids.json`

The delete-memory function removes derived memory, not LM Studio source conversations.

## Git hygiene

Never commit:

- `.venv/`
- `data/memory.db`
- FAISS indexes
- conversation JSON
- API tokens
- personal chat exports

The included `.gitignore` excludes these by default.

## MCP caution

LM Studio correctly warns that MCP servers can expose tools with broad capabilities. This server exposes only memory retrieval functionality; review code before installing third-party modifications.
