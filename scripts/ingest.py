from __future__ import annotations
import argparse
from datetime import datetime, timezone
from pathlib import Path
from common import (bump_memory_generation,connect_db,ensure_schema,load_config,
                    rebuild_faiss,stable_key)
from lmstudio_parser import conversation_files,parse_conversation
from writer_lock import WriterLockUnavailable,writer_ownership

def chunk_text(text,size,overlap):
    text=text.strip()
    if not text:return []
    if len(text)<=size:return [text]
    out=[]; start=0
    while start<len(text):
        end=min(len(text),start+size)
        cut=max(text.rfind("\n\n",start,end),text.rfind(". ",start,end))
        if cut>start+size//2:end=cut+2
        part=text[start:end].strip()
        if part:out.append(part)
        if end>=len(text):break
        start=max(start+1,end-overlap)
    return out

def ingest_file(path: Path,rebuild=False):
    cfg=load_config()
    with writer_ownership(cfg["db_path"]):
        return _ingest_file(path,rebuild,cfg)

def _ingest_file(path: Path,rebuild,cfg):
    before=path.stat(); meta,turns=parse_conversation(path); after=path.stat()
    before_version=(before.st_mtime_ns,before.st_size)
    after_version=(after.st_mtime_ns,after.st_size)
    if before_version!=after_version:
        raise RuntimeError("source conversation changed while it was being ingested")
    mtime=after.st_mtime; now=datetime.now(timezone.utc).isoformat()
    conn=connect_db()
    try:
        conn.execute("BEGIN")
        conn.execute("DELETE FROM chunks WHERE source_path=?",(str(path),))
        n=0
        for turn in turns:
            for ci,piece in enumerate(chunk_text(turn["text"],int(cfg["chunk_chars"]),int(cfg["chunk_overlap"]))):
                key=stable_key(meta["conversation_id"],turn["message_index"],ci,piece)
                conn.execute("""INSERT INTO chunks
                (conversation_id,title,timestamp,speaker,text,source_path,stable_key,
                 source_mtime,message_index,chunk_index,indexed_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (meta["conversation_id"],meta["title"],turn["timestamp"],turn["speaker"],
                 piece,str(path),key,mtime,turn["message_index"],ci,now)); n+=1
        conn.execute("""INSERT INTO source_files
            (source_path,source_mtime_ns,source_size,indexed_at) VALUES(?,?,?,?)
            ON CONFLICT(source_path) DO UPDATE SET
                source_mtime_ns=excluded.source_mtime_ns,
                source_size=excluded.source_size,
                indexed_at=excluded.indexed_at""",
            (str(path),after.st_mtime_ns,after.st_size,now))
        bump_memory_generation(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    if rebuild: rebuild_faiss(verbose=False)
    return n

def ingest_all(folder=None):
    cfg=load_config()
    try:
        with writer_ownership(cfg["db_path"]):
            ensure_schema(); folder=folder or Path(cfg["conversation_dir"])
            files=list(conversation_files(folder)); ok=chunks=0
            for path in files:
                try:
                    n=ingest_file(path,False); print(f"[OK] {path.name}: {n} chunks"); ok+=1; chunks+=n
                except Exception as e: print(f"[SKIP] {path}: {e}")
            total=rebuild_faiss(verbose=True)
            print(f"\nIngested {ok}/{len(files)} files; {chunks} chunks; FAISS={total}")
            return ok,chunks
    except WriterLockUnavailable:
        return 0,0

if __name__=="__main__":
    p=argparse.ArgumentParser(); p.add_argument("folder",nargs="?"); a=p.parse_args()
    ingest_all(Path(a.folder) if a.folder else None)
