from pathlib import Path
import json
import sqlite3
import time
import common
from common import (bump_memory_generation,configured_writer_ownership,connect_db,
                    ensure_schema,load_config,rebuild_faiss)
import derived_reset
import installed_app
from ingest import ingest_all,ingest_file
from source_discovery import SourceDirectoryUnavailable, conversation_snapshot
from writer_lock import (acquire_writer_lock,release_writer_lock,
                         writer_lock_is_owned,WriterLockUnavailable)

def snapshot(folder):
    return conversation_snapshot(Path(folder))

def successful_source_versions():
    conn=connect_db()
    try:
        rows=conn.execute("""SELECT source_path,source_mtime_ns,source_size
                             FROM source_files""").fetchall()
        return {
            str(row["source_path"]):
                ((int(row["source_mtime_ns"]),int(row["source_size"]))
                 if row["source_mtime_ns"] is not None and row["source_size"] is not None
                 else None)
            for row in rows
        }
    finally:
        conn.close()

def acquire_resident_lock(cfg=None):
    cfg=cfg or load_config()
    return acquire_writer_lock(cfg["db_path"])

def release_resident_lock(handle):
    release_writer_lock(handle)

def reconcile_removed_path(path):
    with configured_writer_ownership():
        conn=connect_db()
        try:
            conn.execute("BEGIN")
            removed=conn.execute("DELETE FROM chunks WHERE source_path=?",(str(path),)).rowcount
            state_removed=conn.execute(
                "DELETE FROM source_files WHERE source_path=?",(str(path),)).rowcount
            if removed or state_removed: bump_memory_generation(conn)
            conn.commit()
            return removed
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

def process_current_snapshot(current):
    represented=successful_source_versions()
    removed=[Path(path) for path in represented if path not in current]
    changed=[Path(path) for path,version in current.items()
             if path not in represented or represented[path]!=version]
    removed_ok=updated_ok=failed=0
    for path in removed:
        try:
            n=reconcile_removed_path(path); print(f"[REMOVED] {path.name}: {n} chunks")
            removed_ok+=1
        except Exception as e:
            failed+=1; print(f"[REMOVE/RETRY] {path.name}: {e}")
    for path in changed:
        for attempt in range(4):
            try:
                n=ingest_file(path,False); print(f"[UPDATED] {path.name}: {n} chunks")
                updated_ok+=1; break
            except Exception as e:
                if attempt==3:
                    failed+=1; print(f"[WAIT/SKIP] {path.name}: {e}")
                else: time.sleep(.75)
    vectors=None
    if removed_ok or updated_ok:
        vectors=rebuild_faiss(verbose=False); print(f"[INDEX] {vectors} vectors")
    return {
        "removed": removed_ok,
        "updated": updated_ok,
        "failed": failed,
        "vectors": vectors,
    }

def indexed_counts():
    conn=connect_db()
    try:
        conversations=conn.execute(
            "SELECT COUNT(DISTINCT conversation_id) FROM chunks"
        ).fetchone()[0]
        chunks=conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        return int(conversations),int(chunks)
    finally:
        conn.close()

def reconcile_once():
    cfg=load_config(); lock=acquire_resident_lock(cfg)
    if lock is None:
        print("Memory Matrix resident is already managing ingestion. No changes were made.")
        return False
    try:
        folder=Path(cfg["conversation_dir"])
        try:
            current=snapshot(folder)
        except SourceDirectoryUnavailable as exc:
            print(f"[SOURCE UNAVAILABLE] {exc}. Stored memory was not changed.")
            return False
        ensure_schema()
        print(f"Source files scanned: {len(current)}")
        if not current:
            print("WARNING: No LM Studio conversation files were found at the configured path.")
            before_conversations,before_chunks=indexed_counts()
            if before_chunks:
                print(
                    "WARNING: Existing derived memory is present; confirm the source path before "
                    "accepting an empty-source reconciliation."
                )
        result=process_current_snapshot(current)
        final_conversations,final_chunks=indexed_counts()
        print("Reconciliation complete")
        print(f"Ingested/updated: {result['updated']}")
        print(f"Removed/reconciled: {result['removed']}")
        print(f"Failures pending retry: {result['failed']}")
        print(f"Final indexed conversations: {final_conversations}")
        print(f"Final indexed chunks: {final_chunks}")
        return result["failed"]==0
    finally:
        release_resident_lock(lock)

def resident(initial_ingest, stop_requested=None, poll_wait=None):
    cfg=load_config(); lock=acquire_resident_lock(cfg)
    if lock is None:
        print("\nMemory Matrix resident is already running.")
        return False
    try:
        ensure_schema(); folder=Path(cfg["conversation_dir"]); poll=max(1,int(cfg["poll_seconds"]))
        try:
            process_current_snapshot(snapshot(folder))
        except SourceDirectoryUnavailable as e:
            print(f"[SOURCE UNAVAILABLE] {e}. Stored memory was not changed; retrying.")
        print("\nMemory Matrix resident running")
        print(f"Watching: {folder}")
        print("Press Ctrl+C to stop.")
        try:
            while True:
                if stop_requested is not None and stop_requested():
                    print("\nResident service stopped.")
                    break
                if poll_wait is not None:
                    if poll_wait(poll):
                        print("\nResident service stopped.")
                        break
                else:
                    time.sleep(poll)
                try:
                    current=snapshot(folder)
                except SourceDirectoryUnavailable as e:
                    print(f"[SOURCE UNAVAILABLE] {e}. Stored memory was not changed; retrying.")
                    continue
                process_current_snapshot(current)
        except KeyboardInterrupt: print("\nResident service stopped.")
        return True
    finally:
        release_resident_lock(lock)

def delete_memory():
    cfg=load_config()
    print("\nOriginal LM Studio conversations will NOT be deleted.")
    print("Memory Matrix derived database and index data WILL be deleted.")
    if input("Type DELETE to continue: ").strip()!="DELETE":
        print("Cancelled."); return False
    try:
        result=derived_reset.reset_derived_memory(cfg)
        if result:
            print("Derived memory reset completed successfully.")
            print("The resident or manual reconcile can rebuild it from LM Studio chats.")
        return result
    except WriterLockUnavailable:
        print("The resident or another writer is active. No derived data was deleted.")
        return False
    except Exception as exc:
        print(f"[DELETE FAILED] Derived memory was not fully removed: {exc}")
        print("Empty memory was not recreated. LM Studio source chats were not touched.")
        return False

def status():
    cfg=load_config()
    app_dir=Path(__file__).resolve().parents[1]
    installed_app.check(app_dir,Path(common.CONFIG_PATH),write_snippet=False)
    db=Path(cfg["db_path"])
    print(f"SQLite database: {db}")
    if db.is_file():
        connection=None
        try:
            connection=sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True)
            connection.execute("PRAGMA query_only=ON")
            chunks=connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            conversations=connection.execute(
                "SELECT COUNT(DISTINCT conversation_id) FROM chunks"
            ).fetchone()[0]
            represented=connection.execute("SELECT COUNT(*) FROM source_files").fetchone()[0]
            last=connection.execute("SELECT MAX(indexed_at) FROM chunks").fetchone()[0]
            row=connection.execute(
                "SELECT value FROM memory_meta WHERE key='memory_generation'"
            ).fetchone()
            sqlite_generation=row[0] if row else None
            print(f"Indexed conversations: {conversations}")
            print(f"Represented source files: {represented}")
            print(f"Indexed chunks: {chunks}")
            print(f"Last indexed: {last or 'never'}")
            print(f"SQLite generation: {sqlite_generation or 'missing'}")
        except Exception as exc:
            sqlite_generation=None
            print(f"[WARN] SQLite status unavailable: {type(exc).__name__}: {exc}")
        finally:
            if connection is not None: connection.close()
        print(f"SQLite size: {(db.stat().st_size/1048576):.2f} MB")
    else:
        sqlite_generation=None
        print("Indexed conversations: 0")
        print("Indexed chunks: 0")
        print("SQLite state: not created")

    manifest_path=Path(cfg["faiss_manifest_path"])
    try:
        manifest=json.loads(manifest_path.read_text(encoding="utf-8"))
        semantic_generation=manifest.get("generation")
        vector_count=manifest.get("vector_count")
        state=("current" if sqlite_generation and semantic_generation==sqlite_generation
               else "rebuild required")
        print(f"Semantic generation: {semantic_generation or 'missing'}")
        print(f"Semantic vectors: {vector_count if vector_count is not None else 'unknown'}")
        print(f"Semantic state: {state}")
    except FileNotFoundError:
        print("Semantic state: not built")
    except Exception as exc:
        print(f"Semantic state: invalid ({type(exc).__name__}); rebuild required")

    print(
        "Writer ownership: active resident/writer"
        if writer_lock_is_owned(cfg["db_path"])
        else "Writer ownership: available"
    )
    return True

def menu():
    while True:
        print("""\nMemory Matrix Maintenance

1. Status / Configuration Check
2. Ingest / Reconcile Conversations
3. Delete / Reset Derived Memory
4. Exit""")
        x=input("> ").strip()
        if x=="1": status()
        elif x=="2": reconcile_once()
        elif x=="3": delete_memory()
        elif x=="4": break
        else: print("Unknown choice.")

def main(argv=None):
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("command",nargs="?",choices=("status","reconcile","reset"))
    args=parser.parse_args(argv)
    if args.command=="status": return 0 if status() else 1
    if args.command=="reconcile": return 0 if reconcile_once() else 1
    if args.command=="reset": return 0 if delete_memory() else 1
    menu(); return 0

if __name__=="__main__": raise SystemExit(main())
