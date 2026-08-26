from common import (WriterLockUnavailable,configured_writer_ownership,
                    ensure_schema,connect_db)
if __name__=="__main__":
    try:
        with configured_writer_ownership():
            ensure_schema(); c=connect_db()
            print("Memory database ready.")
            for r in c.execute("SELECT name FROM sqlite_master WHERE type IN ('table','trigger','index') ORDER BY name"):
                print(" -",r[0])
            c.close()
    except WriterLockUnavailable:
        pass
