# Architecture

```text
LM Studio native chat UI
        |
        v
tool-capable local model
        |
        | MCP: search_memory(query)
        v
FastMCP memory server
        |
        +-----------------------+
        |                       |
        v                       v
SQLite FTS5                FAISS
keyword/exact              semantic
retrieval                  retrieval
        \                       /
         \                     /
          +---- hybrid rank ---+
                    |
                    v
          relevant prior chunks
```

In parallel:

```text
%USERPROFILE%\.lmstudio\conversations
                    |
                    v
          resident memory watcher
                    |
                    v
      parse -> chunk -> SQLite/FTS5
                    |
                    v
      Nomic embeddings via LM Studio API
                    |
                    v
                  FAISS
```

## Design goals

- Preserve the native LM Studio chat interface.
- Keep memory local and rebuildable.
- Do not modify LM Studio conversation JSON.
- Use exact and semantic retrieval together.
- Keep source conversations separate from derived memory.
- Make the memory layer optional: disabling MCP or the resident service leaves LM Studio usable normally.

## Current indexing strategy

FAISS uses a flat inner-product index with normalized vectors. That is intentionally simple and exact for personal-scale archives. If the corpus grows into the hundreds of thousands or millions of chunks, HNSW or IVF would become reasonable future options.

## Conversation schema isolation

LM Studio documents that chats are stored as JSON but warns users not to rely on the internal structure. For that reason, all LM Studio JSON interpretation is isolated in `scripts/lmstudio_parser.py`.
