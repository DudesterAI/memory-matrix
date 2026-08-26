from __future__ import annotations
import hashlib, json, os, shutil, sqlite3, uuid
from pathlib import Path
from typing import Any
import faiss, numpy as np, requests
from writer_lock import WriterLockUnavailable,writer_ownership

BASE = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get("MEMORY_MATRIX_CONFIG_PATH", BASE / "config.json"))

def load_config() -> dict[str, Any]:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    cfg["conversation_dir"] = os.path.expandvars(cfg["conversation_dir"])
    for key in ("db_path","faiss_index_path","faiss_ids_path"):
        p = Path(cfg[key])
        if not p.is_absolute(): p = BASE / p
        cfg[key] = str(p)
    manifest = Path(cfg.get("faiss_manifest_path") or
                    str(Path(cfg["faiss_index_path"]).with_suffix(".manifest.json")))
    if not manifest.is_absolute(): manifest = BASE / manifest
    cfg["faiss_manifest_path"] = str(manifest)
    return cfg

def connect_db() -> sqlite3.Connection:
    cfg = load_config()
    conn = sqlite3.connect(cfg["db_path"])
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn

def _columns(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}

def configured_writer_ownership():
    return writer_ownership(load_config()["db_path"])

def ensure_schema() -> None:
    cfg = load_config()
    with writer_ownership(cfg["db_path"]):
        _ensure_schema(cfg)

def _ensure_schema(cfg) -> None:
    Path(cfg["db_path"]).parent.mkdir(parents=True, exist_ok=True)
    Path(cfg["faiss_index_path"]).parent.mkdir(parents=True, exist_ok=True)
    Path(cfg["faiss_ids_path"]).parent.mkdir(parents=True, exist_ok=True)
    Path(cfg["faiss_manifest_path"]).parent.mkdir(parents=True, exist_ok=True)
    conn = connect_db()
    conn.execute("""CREATE TABLE IF NOT EXISTS chunks (
        id INTEGER PRIMARY KEY, conversation_id TEXT, title TEXT, timestamp TEXT,
        speaker TEXT, text TEXT NOT NULL, source_path TEXT)""")
    cols = _columns(conn, "chunks")
    for name, decl in {
        "stable_key":"TEXT","source_mtime":"REAL","message_index":"INTEGER",
        "chunk_index":"INTEGER","indexed_at":"TEXT"}.items():
        if name not in cols:
            conn.execute(f"ALTER TABLE chunks ADD COLUMN {name} {decl}")
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_chunks_stable_key
                    ON chunks(stable_key) WHERE stable_key IS NOT NULL""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_source_path ON chunks(source_path)")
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
    conn.execute("""CREATE TABLE IF NOT EXISTS source_files (
        source_path TEXT PRIMARY KEY,
        source_mtime_ns INTEGER,
        source_size INTEGER,
        indexed_at TEXT NOT NULL)""")
    conn.execute("""INSERT OR IGNORE INTO source_files
                    (source_path,source_mtime_ns,source_size,indexed_at)
                    SELECT source_path,NULL,NULL,COALESCE(MAX(indexed_at),'')
                    FROM chunks WHERE source_path IS NOT NULL
                    GROUP BY source_path""")
    conn.execute("INSERT OR IGNORE INTO memory_meta(key,value) VALUES(?,?)",
                 ("memory_generation", uuid.uuid4().hex))
    conn.commit(); conn.close()

def memory_generation(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT value FROM memory_meta WHERE key=?",
                       ("memory_generation",)).fetchone()
    if not row or not isinstance(row[0], str) or not row[0]:
        raise RuntimeError("SQLite memory generation is missing or invalid")
    return row[0]

def bump_memory_generation(conn: sqlite3.Connection) -> str:
    generation = uuid.uuid4().hex
    conn.execute("""INSERT INTO memory_meta(key,value) VALUES(?,?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                 ("memory_generation", generation))
    return generation

def stable_key(*parts) -> str:
    raw = "\x1f".join("" if p is None else str(p) for p in parts)
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()

def embedding(text: str, task: str = "document") -> np.ndarray:
    cfg = load_config()
    prefix = "search_query: " if task == "query" else "search_document: "
    r = requests.post(cfg["lmstudio_embeddings_url"],
        json={"model":cfg["embedding_model"],"input":prefix+text}, timeout=120)
    r.raise_for_status()
    return np.asarray(r.json()["data"][0]["embedding"], dtype="float32")

def _write_json_fsynced(path: Path, value: Any) -> None:
    with path.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, separators=(",", ":"))
        handle.flush()
        os.fsync(handle.fileno())

def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

def _generation_paths(cfg: dict[str, Any], generation: str):
    ip = Path(cfg["faiss_index_path"])
    jp = Path(cfg["faiss_ids_path"])
    return (ip.with_name(f"{ip.stem}.{generation}{ip.suffix}"),
            jp.with_name(f"{jp.stem}.{generation}{jp.suffix}"))

def _manifest_path(cfg: dict[str, Any]) -> Path:
    return Path(cfg["faiss_manifest_path"])

def _publish_manifest(path: Path, manifest: dict[str, Any]) -> None:
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        _write_json_fsynced(temp, manifest)
        os.replace(temp, path)
    finally:
        if temp.exists(): temp.unlink()

def _write_legacy_compatibility_files(cfg: dict[str, Any], source_index: Path,
                                      ids: list[int]) -> None:
    """Keep configured legacy paths for tooling; retrieval never trusts them."""
    ip, jp = Path(cfg["faiss_index_path"]), Path(cfg["faiss_ids_path"])
    shutil.copyfile(source_index, ip)
    _write_json_fsynced(jp, ids)

def rebuild_faiss(verbose=True) -> int:
    cfg = load_config()
    with writer_ownership(cfg["db_path"]):
        return _rebuild_faiss(cfg,verbose)

def _rebuild_faiss(cfg,verbose=True) -> int:
    conn = connect_db()
    conn.execute("BEGIN")
    generation = memory_generation(conn)
    rows = conn.execute("SELECT id,title,text FROM chunks ORDER BY id").fetchall()
    conn.close()
    manifest_path = _manifest_path(cfg)
    if not rows:
        check = connect_db()
        try: current_generation = memory_generation(check)
        finally: check.close()
        if current_generation != generation:
            raise RuntimeError("SQLite changed during semantic index rebuild; rebuild required")
        _publish_manifest(manifest_path, {
            "format_version": 1, "generation": generation, "empty": True,
            "vector_count": 0, "dimension": None,
        })
        return 0
    vecs, ids = [], []
    for r in rows:
        vecs.append(embedding(f"{r['title'] or ''}\n{r['text']}", "document"))
        ids.append(int(r["id"]))
        if verbose: print(f"Embedded chunk {r['id']}")
    m = np.vstack(vecs).astype("float32"); faiss.normalize_L2(m)
    index = faiss.IndexFlatIP(m.shape[1]); index.add(m)
    final_index, final_ids = _generation_paths(cfg, generation)
    temp_index = final_index.with_name(f".{final_index.name}.{uuid.uuid4().hex}.tmp")
    temp_ids = final_ids.with_name(f".{final_ids.name}.{uuid.uuid4().hex}.tmp")
    try:
        faiss.write_index(index, str(temp_index))
        ids_document = {
            "format_version": 1, "generation": generation,
            "vector_count": len(ids), "dimension": int(m.shape[1]), "ids": ids,
        }
        _write_json_fsynced(temp_ids, ids_document)
        check_index = faiss.read_index(str(temp_index))
        check_ids = json.loads(temp_ids.read_text(encoding="utf-8"))
        if int(check_index.ntotal) != len(ids) or check_ids != ids_document:
            raise RuntimeError("semantic index validation failed before publication")
        os.replace(temp_index, final_index)
        os.replace(temp_ids, final_ids)
        manifest = {
            "format_version": 1, "generation": generation, "empty": False,
            "index_file": final_index.name, "ids_file": final_ids.name,
            "vector_count": len(ids), "dimension": int(m.shape[1]),
            "index_sha256": _sha256_file(final_index),
            "ids_sha256": _sha256_file(final_ids),
        }
        check = connect_db()
        try: current_generation = memory_generation(check)
        finally: check.close()
        if current_generation != generation:
            raise RuntimeError("SQLite changed during semantic index rebuild; rebuild required")
        _publish_manifest(manifest_path, manifest)
        _write_legacy_compatibility_files(cfg, final_index, ids)
        return int(index.ntotal)
    finally:
        for path in (temp_index, temp_ids):
            if path.exists(): path.unlink()

def _index_dimension(index) -> int | None:
    value = getattr(index, "d", getattr(index, "dimension", None))
    return int(value) if isinstance(value, (int, np.integer)) and int(value) > 0 else None

def load_faiss_state(sqlite_generation: str):
    cfg = load_config(); mp = _manifest_path(cfg)
    unavailable = lambda reason: (None, [], {
        "available": False, "rebuild_required": True, "diagnostic": reason})
    try:
        manifest = json.loads(mp.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("format_version") != 1:
            return unavailable("semantic manifest is missing or invalid; rebuild required")
        if manifest.get("generation") != sqlite_generation:
            return unavailable("SQLite memory is newer than the published semantic index; rebuild required")
        if manifest.get("empty") is True:
            if manifest.get("vector_count") != 0:
                return unavailable("empty semantic manifest has invalid metadata; rebuild required")
            return None, [], {"available": False, "rebuild_required": False,
                              "diagnostic": "semantic index is empty"}
        required = ("index_file", "ids_file", "vector_count", "dimension",
                    "index_sha256", "ids_sha256")
        if any(key not in manifest for key in required):
            return unavailable("semantic manifest metadata is incomplete; rebuild required")
        index_name, ids_name = manifest["index_file"], manifest["ids_file"]
        if (not isinstance(index_name, str) or not isinstance(ids_name, str) or
                Path(index_name).name != index_name or Path(ids_name).name != ids_name):
            return unavailable("semantic manifest file metadata is invalid; rebuild required")
        expected_count, expected_dimension = manifest["vector_count"], manifest["dimension"]
        if (type(expected_count) is not int or expected_count < 1 or
                type(expected_dimension) is not int or expected_dimension < 1):
            return unavailable("semantic manifest count or dimension is invalid; rebuild required")
        ip, jp = mp.parent / index_name, mp.parent / ids_name
        if not ip.is_file() or not jp.is_file():
            return unavailable("published semantic generation files are missing; rebuild required")
        if _sha256_file(ip) != manifest["index_sha256"] or _sha256_file(jp) != manifest["ids_sha256"]:
            return unavailable("published semantic generation checksum failed; rebuild required")
        ids_document = json.loads(jp.read_text(encoding="utf-8"))
        if not isinstance(ids_document, dict) or ids_document.get("format_version") != 1:
            return unavailable("semantic ID map is invalid; rebuild required")
        ids = ids_document.get("ids")
        if (ids_document.get("generation") != sqlite_generation or
                not isinstance(ids, list) or
                any(type(value) is not int for value in ids) or
                len(set(ids)) != len(ids)):
            return unavailable("semantic ID map metadata is invalid; rebuild required")
        index = faiss.read_index(str(ip))
        count, dimension = int(index.ntotal), _index_dimension(index)
        if (count != len(ids) or count != expected_count or
                ids_document.get("vector_count") != expected_count):
            return unavailable("FAISS vector count does not match the ID map; rebuild required")
        if (dimension != expected_dimension or ids_document.get("dimension") != expected_dimension):
            return unavailable("FAISS vector dimension metadata does not match; rebuild required")
        return index, ids, {"available": True, "rebuild_required": False,
                            "diagnostic": "semantic index generation validated"}
    except Exception as exc:
        return unavailable(f"semantic index unavailable ({type(exc).__name__}); rebuild required")

def load_faiss():
    conn = connect_db()
    try: generation = memory_generation(conn)
    finally: conn.close()
    index, ids, _ = load_faiss_state(generation)
    return index, ids

def hybrid_search(query: str, top_k: int | None = None, with_status: bool = False):
    cfg = load_config(); top_k = top_k or int(cfg["default_top_k"])
    sw, kw = float(cfg["hybrid_semantic_weight"]), float(cfg["hybrid_keyword_weight"])
    ck = max(top_k*4,20)
    semantic = {}; conn = connect_db(); conn.execute("BEGIN")
    generation = memory_generation(conn)
    index, ids, semantic_status = load_faiss_state(generation)
    if index is not None and ids:
        try:
            q = embedding(query,"query").reshape(1,-1)
            if q.shape[1] != _index_dimension(index):
                raise ValueError("query vector dimension does not match FAISS index")
            faiss.normalize_L2(q)
            scores, locs = index.search(q, min(ck,index.ntotal))
            for s,l in zip(scores[0],locs[0]):
                if 0 <= l < len(ids): semantic[int(ids[l])] = float(s)
        except Exception as exc:
            semantic = {}
            semantic_status = {"available": False, "rebuild_required": True,
                "diagnostic": f"semantic query validation failed ({type(exc).__name__}); rebuild required"}
    keyword = {}
    try:
        rows = conn.execute("""SELECT rowid,bm25(chunks_fts) rank FROM chunks_fts
                               WHERE chunks_fts MATCH ? ORDER BY rank LIMIT ?""",
                            (query,ck)).fetchall()
    except sqlite3.OperationalError:
        terms=[t for t in query.replace('"'," ").split() if t]
        safe=" OR ".join(f'"{t}"' for t in terms[:12])
        rows = conn.execute("""SELECT rowid,bm25(chunks_fts) rank FROM chunks_fts
                               WHERE chunks_fts MATCH ? ORDER BY rank LIMIT ?""",
                            (safe,ck)).fetchall() if safe else []
    for i,r in enumerate(rows): keyword[int(r["rowid"])] = 1/(1+i)
    ranked=[]
    for cid in set(semantic)|set(keyword):
        s=semantic.get(cid,0.0); s01=max(0,min(1,(s+1)/2)); k=keyword.get(cid,0.0)
        ranked.append((sw*s01+kw*k,cid,s,k))
    ranked.sort(reverse=True)
    out=[]
    for score,cid,s,k in ranked[:top_k]:
        r=conn.execute("""SELECT id,conversation_id,title,timestamp,speaker,text,source_path
                          FROM chunks WHERE id=?""",(cid,)).fetchone()
        if r:
            d=dict(r); d.update(score=round(score,4),semantic_score=round(s,4),
                                keyword_score=round(k,4)); out.append(d)
    conn.close()
    if with_status: return out, semantic_status
    return out
