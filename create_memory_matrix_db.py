#!/usr/bin/env python3
from __future__ import annotations
import argparse, sqlite3, sys, uuid
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import derived_reset
from common import load_config
from writer_lock import WriterLockUnavailable,writer_ownership

def verify_fts5(conn):
    conn.execute("CREATE VIRTUAL TABLE temp.__fts5_test USING fts5(text)")
    conn.execute("DROP TABLE temp.__fts5_test")

def create_schema(conn):
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("""CREATE TABLE IF NOT EXISTS chunks (
        id INTEGER PRIMARY KEY,
        conversation_id TEXT,
        title TEXT,
        timestamp TEXT,
        speaker TEXT,
        text TEXT NOT NULL,
        source_path TEXT,
        stable_key TEXT,
        source_mtime REAL,
        message_index INTEGER,
        chunk_index INTEGER,
        indexed_at TEXT
    )""")
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_chunks_stable_key
                    ON chunks(stable_key) WHERE stable_key IS NOT NULL""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_source_path ON chunks(source_path)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_conversation_id ON chunks(conversation_id)")
    conn.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts
                    USING fts5(title,text,content='chunks',content_rowid='id')""")
    for t in ("chunks_ai","chunks_ad","chunks_au"):
        conn.execute(f"DROP TRIGGER IF EXISTS {t}")
    conn.execute("""CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN
        INSERT INTO chunks_fts(rowid,title,text) VALUES(new.id,new.title,new.text); END""")
    conn.execute("""CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN
        INSERT INTO chunks_fts(chunks_fts,rowid,title,text)
        VALUES('delete',old.id,old.title,old.text); END""")
    conn.execute("""CREATE TRIGGER chunks_au AFTER UPDATE ON chunks BEGIN
        INSERT INTO chunks_fts(chunks_fts,rowid,title,text)
        VALUES('delete',old.id,old.title,old.text);
        INSERT INTO chunks_fts(rowid,title,text) VALUES(new.id,new.title,new.text); END""")
    conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
    conn.execute("""CREATE TABLE IF NOT EXISTS memory_meta (
        key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
    conn.execute("INSERT OR IGNORE INTO memory_meta(key,value) VALUES(?,?)",
                 ("memory_generation", uuid.uuid4().hex))

def main():
    p = argparse.ArgumentParser(description="Create/repair LM Studio Memory Matrix SQLite database.")
    p.add_argument("--db")
    p.add_argument("--reset", action="store_true")
    a = p.parse_args()

    configured = load_config()
    db = Path(a.db) if a.db else Path(configured["db_path"])
    if a.reset:
        print("\nDeletes derived memory only; LM Studio chats remain untouched.")
        confirm = input("Type DELETE to continue: ").strip()
        if confirm != "DELETE":
            print("Cancelled.")
            return
        cfg = configured
        cfg["db_path"] = str(db)
        try:
            derived_reset.reset_derived_memory(cfg)
        except WriterLockUnavailable:
            return
        except Exception as exc:
            print(f"[DELETE FAILED] Derived memory was not fully removed: {exc}")
            print("Empty memory was not recreated. LM Studio source chats were not touched.")
            return
        print("MEMORY MATRIX DATABASE READY")
        print(f"Path: {db}")
        print("Existing chunks preserved: 0")
        print("FTS5 + INSERT/DELETE/UPDATE triggers: OK")
        return

    try:
        with writer_ownership(db):
            db.parent.mkdir(parents=True, exist_ok=True)

            conn = sqlite3.connect(db)
            try:
                verify_fts5(conn)
                create_schema(conn)
                conn.commit()
                count = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            finally:
                conn.close()
    except WriterLockUnavailable:
        return

    print("MEMORY MATRIX DATABASE READY")
    print(f"Path: {db}")
    print(f"Existing chunks preserved: {count}")
    print("FTS5 + INSERT/DELETE/UPDATE triggers: OK")

if __name__ == "__main__":
    main()
