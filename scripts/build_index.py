from common import (WriterLockUnavailable,configured_writer_ownership,
                    ensure_schema,rebuild_faiss)
if __name__=="__main__":
    try:
        with configured_writer_ownership():
            ensure_schema()
            print(f"FAISS index created with {rebuild_faiss(verbose=True)} vectors.")
    except WriterLockUnavailable:
        pass
