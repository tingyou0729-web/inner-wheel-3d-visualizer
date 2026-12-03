"""工作資料夾與 SQLite 狀態庫（快取、續跑、批次與花費紀錄）。只有主行程會寫入。"""

from __future__ import annotations

import json
import sqlite3
import time
import zlib

from .textsafe import safe_obj, safe_text
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS docs(
    doc_id TEXT PRIMARY KEY, path TEXT, filename TEXT, sha1 TEXT, size INTEGER,
    n_pages INTEGER, status TEXT, error TEXT, scan_version TEXT, info TEXT, guess TEXT,
    updated_at REAL);
CREATE TABLE IF NOT EXISTS pages(
    doc_id TEXT, page_no INTEGER, stage TEXT, version TEXT, data TEXT, updated_at REAL,
    PRIMARY KEY(doc_id, page_no, stage));
CREATE TABLE IF NOT EXISTS errors(
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, doc_id TEXT, path TEXT, stage TEXT,
    page_no INTEGER, message TEXT);
CREATE TABLE IF NOT EXISTS usage_log(
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, day TEXT, source TEXT, ref TEXT,
    model TEXT, input_tokens INTEGER, output_tokens INTEGER, api_equivalent_usd REAL);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT, updated_at REAL);
CREATE INDEX IF NOT EXISTS idx_pages_stage ON pages(stage);
"""


class Workspace:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "state.sqlite"
        self.output = self.root / "output"
        self.pilot_dir = self.root / "pilot"
        self.uploads = self.root / "uploads"
        self._conn: sqlite3.Connection | None = None
        with self.connect() as c:
            c.executescript(SCHEMA)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(pages)")}
            if "meta" not in cols:                       # 舊版狀態庫升級
                c.execute("ALTER TABLE pages ADD COLUMN meta TEXT")
            for r in c.execute("SELECT rowid, stage, data FROM pages WHERE meta IS NULL").fetchall():
                c.execute("UPDATE pages SET meta=? WHERE rowid=?",
                          (json.dumps(page_meta(r["stage"], _unpack(r["data"])), ensure_ascii=False), r["rowid"]))

    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(self.db_path, timeout=60, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
        return self._conn

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        c = self.conn()
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    # ------------------------------------------------------------ docs
    def get_doc(self, doc_id: str) -> sqlite3.Row | None:
        return self.conn().execute("SELECT * FROM docs WHERE doc_id=?", (doc_id,)).fetchone()

    def upsert_doc(self, doc_id: str, **fields: Any) -> None:
        fields = {k: (json.dumps(safe_obj(v), ensure_ascii=False) if isinstance(v, (dict, list)) else safe_obj(v))
                  for k, v in fields.items()}
        fields["updated_at"] = time.time()
        with self.connect() as c:
            exists = c.execute("SELECT 1 FROM docs WHERE doc_id=?", (doc_id,)).fetchone()
            if exists:
                sets = ", ".join(f"{k}=?" for k in fields)
                c.execute(f"UPDATE docs SET {sets} WHERE doc_id=?", (*fields.values(), doc_id))
            else:
                cols = ", ".join(["doc_id", *fields])
                qs = ", ".join("?" * (len(fields) + 1))
                c.execute(f"INSERT INTO docs({cols}) VALUES({qs})", (doc_id, *fields.values()))

    def docs(self, status: str | None = None) -> list[sqlite3.Row]:
        if status:
            return self.conn().execute("SELECT * FROM docs WHERE status=? ORDER BY filename",
                                       (status,)).fetchall()
        return self.conn().execute("SELECT * FROM docs ORDER BY filename").fetchall()

    # ------------------------------------------------------------ pages
    def put_pages(self, doc_id: str, stage: str, version: str, items: list[tuple[int, dict]]) -> None:
        now = time.time()
        with self.connect() as c:
            c.executemany(
                "INSERT OR REPLACE INTO pages(doc_id, page_no, stage, version, data, meta, updated_at) "
                "VALUES(?,?,?,?,?,?,?)",
                [(doc_id, p, stage, version, _pack(d),
                  json.dumps(page_meta(stage, d), ensure_ascii=False), now) for p, d in items])

    def page_meta_rows(self, stage: str | None = None, doc_id: str | None = None) -> list[sqlite3.Row]:
        """只讀輕量狀態（不解析整頁內容），給摘要與待辦清單使用。"""
        q, args = "SELECT doc_id, page_no, stage, version, meta FROM pages WHERE 1=1", []
        if stage:
            q += " AND stage=?"
            args.append(stage)
        if doc_id:
            q += " AND doc_id=?"
            args.append(doc_id)
        return self.conn().execute(q + " ORDER BY doc_id, page_no", args).fetchall()

    def get_pages(self, doc_id: str, stage: str) -> dict[int, dict]:
        rows = self.conn().execute("SELECT page_no, data FROM pages WHERE doc_id=? AND stage=?",
                                   (doc_id, stage)).fetchall()
        return {r["page_no"]: _unpack(r["data"]) for r in rows}

    def get_page(self, doc_id: str, page_no: int, stage: str) -> dict | None:
        r = self.conn().execute("SELECT data FROM pages WHERE doc_id=? AND page_no=? AND stage=?",
                                (doc_id, page_no, stage)).fetchone()
        return _unpack(r["data"]) if r else None

    def page_versions(self, doc_id: str, stage: str) -> dict[int, str]:
        rows = self.conn().execute("SELECT page_no, version FROM pages WHERE doc_id=? AND stage=?",
                                   (doc_id, stage)).fetchall()
        return {r["page_no"]: r["version"] for r in rows}

    def delete_stage(self, doc_id: str, stage: str) -> None:
        with self.connect() as c:
            c.execute("DELETE FROM pages WHERE doc_id=? AND stage=?", (doc_id, stage))

    # ------------------------------------------------------------ 小型狀態值
    def set_kv(self, key: str, value: Any) -> None:
        with self.connect() as c:
            c.execute("INSERT OR REPLACE INTO kv(key, value, updated_at) VALUES(?,?,?)",
                      (key, json.dumps(safe_obj(value), ensure_ascii=False), time.time()))

    def get_kv(self, key: str, default: Any = None) -> Any:
        r = self.conn().execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default

    # ------------------------------------------------------------ errors
    def log_error(self, doc_id: str | None, path: str | None, stage: str, message: str,
                  page_no: int | None = None) -> None:
        with self.connect() as c:
            c.execute("INSERT INTO errors(ts, doc_id, path, stage, page_no, message) VALUES(?,?,?,?,?,?)",
                      (time.time(), doc_id, safe_text(path or ""), stage, page_no, safe_text(str(message))[:2000]))

    def errors(self) -> list[sqlite3.Row]:
        return self.conn().execute("SELECT * FROM errors ORDER BY ts").fetchall()


def page_meta(stage: str, d: dict) -> dict:
    """每個階段要快速查詢的欄位。"""
    m = d.get("metrics", {}) if isinstance(d, dict) else {}
    if stage == "text_layer":
        return {"needs_ocr": bool(m.get("needs_ocr")), "reasons": m.get("needs_ocr_reasons", []),
                "w": d.get("width"), "h": d.get("height")}
    if stage == "rapidocr":
        return {"suspicious": bool(m.get("suspicious")), "reasons": m.get("suspicious_reasons", []),
                "w": d.get("width"), "h": d.get("height")}
    if stage == "claude":
        return {"status": d.get("status"), "attempts": d.get("attempts", 0)}
    return {}


def _pack(d: dict) -> bytes:
    """頁面資料以 zlib 壓縮存放（中文 JSON 約可縮小 4–6 倍）。"""
    return zlib.compress(json.dumps(safe_obj(d), ensure_ascii=False).encode("utf-8"), 6)


def _unpack(data: bytes | str) -> dict:
    if isinstance(data, (bytes, bytearray, memoryview)):
        return json.loads(zlib.decompress(bytes(data)).decode("utf-8"))
    return json.loads(data)                      # 舊版未壓縮的資料
