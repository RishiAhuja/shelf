"""SQLite index: one row per file, full-text search, and an event log."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .config import DB_PATH, ROOT, ensure_dirs
from .search_filters import SearchFilters, parse_search

DESCRIPTION_ELIGIBLE = """
    sensitive=0 AND note_private=0 AND keep_on_mac=0 AND kind NOT IN ('key', 'folder')
    AND lower(folder) <> 'personal' AND lower(folder) NOT LIKE 'personal/%'
"""

VISUAL_ELIGIBLE = """
    (kind='image' OR (ext='pdf' AND length(trim(coalesce(text_excerpt, ''))) <= 80))
    AND size < 300 * 1024 * 1024
"""
WAITING_FOR_VISION = f"coalesce(({VISUAL_ELIGIBLE}) AND visual_state IN (0,2), 0)"
VISUAL_COLUMNS = {
    "visual_state": "INTEGER NOT NULL DEFAULT 0",
    "visual_text": "TEXT",
    "visual_context": "TEXT",
    "visual_caption": "TEXT",
    "captured_at": "TEXT",
    "country": "TEXT",
    "visual_digest": "TEXT",
    "visual_analysis": "TEXT",
}
INDEX_ADDITIONS = VISUAL_COLUMNS | {
    "context_state": "INTEGER NOT NULL DEFAULT 0",
    "user_note": "TEXT NOT NULL DEFAULT ''",
    "note_revision": "INTEGER NOT NULL DEFAULT 0",
    "note_private": "INTEGER NOT NULL DEFAULT 0",
    "keep_on_mac": "INTEGER NOT NULL DEFAULT 0",
}
FTS_COLUMNS = ("name", "title", "summary", "tags", "text_excerpt", "folder", "source_url",
               "origin_name", "visual_text", "visual_context", "visual_caption", "user_note")

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    folder TEXT NOT NULL,
    ext TEXT,
    kind TEXT,
    size INTEGER,
    inode INTEGER,
    mtime REAL,
    added_at REAL,
    source_url TEXT,
    title TEXT,
    summary TEXT,
    tags TEXT,
    doc_type TEXT,
    text_excerpt TEXT,
    status TEXT DEFAULT 'indexed',
    confidence REAL,
    suggested_folder TEXT,
    suggested_name TEXT,
    reason TEXT,
    origin_name TEXT,
    sensitive INTEGER DEFAULT 0,
    summarized INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS files_inode ON files(inode);
CREATE INDEX IF NOT EXISTS files_status ON files(status);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,          -- filed | inbox | approved | undone | error
    file_id INTEGER,
    title TEXT,
    message TEXT,
    moves TEXT,                  -- JSON list of [src, dst] pairs, in the order applied
    move_identities TEXT,
    reverses_event_id INTEGER,
    restored_path TEXT,
    undone INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS usage (
    ts REAL NOT NULL,
    purpose TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cost REAL,
    provider TEXT,
    model TEXT,
    elapsed_ms INTEGER
);

CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS pending_moves (id INTEGER PRIMARY KEY, operation TEXT NOT NULL);
"""

FILE_COLS = [
    "path", "name", "folder", "ext", "kind", "size", "inode", "mtime", "added_at", "source_url",
    "title", "summary", "tags", "doc_type", "text_excerpt", "status", "confidence",
    "suggested_folder", "suggested_name", "reason", "origin_name", "sensitive", "summarized", *INDEX_ADDITIONS,
]


def rel_folder(path: str | Path) -> str:
    p = Path(path)
    try:
        return str(p.parent.relative_to(ROOT))
    except ValueError:
        return str(p.parent)


class DB:
    def __init__(self, path: Path = DB_PATH):
        ensure_dirs()
        self.path = path
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self._migrate_search_index()

    def _migrate_search_index(self) -> None:
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            columns = {r[1] for r in self.conn.execute("PRAGMA table_info(files)")}
            for column, spec in INDEX_ADDITIONS.items():
                if column not in columns:
                    self.conn.execute(f"ALTER TABLE files ADD COLUMN {column} {spec}")
            self.conn.execute("CREATE INDEX IF NOT EXISTS files_visual_digest ON files(visual_digest) "
                              "WHERE visual_digest IS NOT NULL")
            event_columns = {r[1] for r in self.conn.execute("PRAGMA table_info(events)")}
            for column, spec in (("move_identities", "TEXT"), ("reverses_event_id", "INTEGER"),
                                 ("restored_path", "TEXT")):
                if column not in event_columns:
                    self.conn.execute(f"ALTER TABLE events ADD COLUMN {column} {spec}")
            usage_columns = {r[1] for r in self.conn.execute("PRAGMA table_info(usage)")}
            for column, spec in (("provider", "TEXT"), ("model", "TEXT"), ("elapsed_ms", "INTEGER")):
                if column not in usage_columns:
                    self.conn.execute(f"ALTER TABLE usage ADD COLUMN {column} {spec}")
            existing = tuple(r[1] for r in self.conn.execute("PRAGMA table_info(files_fts)"))
            if existing == FTS_COLUMNS:
                return
            for trigger in ("files_ai", "files_ad", "files_au"):
                self.conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
            self.conn.execute("DROP TABLE IF EXISTS files_fts")
            keys = ", ".join(FTS_COLUMNS)
            self.conn.execute(f"CREATE VIRTUAL TABLE files_fts USING fts5({keys}, "
                              "content='files', content_rowid='id', tokenize='porter unicode61')")
            new = ", ".join(f"new.{column}" for column in FTS_COLUMNS)
            old = ", ".join(f"old.{column}" for column in FTS_COLUMNS)
            insert = f"INSERT INTO files_fts(rowid, {keys}) VALUES (new.id, {new});"
            remove = f"INSERT INTO files_fts(files_fts, rowid, {keys}) VALUES ('delete', old.id, {old});"
            self.conn.execute(f"CREATE TRIGGER files_ai AFTER INSERT ON files BEGIN {insert} END")
            self.conn.execute(f"CREATE TRIGGER files_ad AFTER DELETE ON files BEGIN {remove} END")
            self.conn.execute(f"CREATE TRIGGER files_au AFTER UPDATE OF {keys} ON files BEGIN {remove} {insert} END")
            self.conn.execute("INSERT INTO files_fts(files_fts) VALUES ('rebuild')")

    # ---- files -----------------------------------------------------------
    def upsert(self, path: str, **fields: Any) -> int:
        with self.lock, self.conn:
            return self._upsert(path, fields)

    def _upsert(self, path: str, fields: dict) -> int:
        fields = {k: v for k, v in fields.items() if k in FILE_COLS}
        fields["path"] = path
        fields.setdefault("name", Path(path).name)
        fields.setdefault("folder", rel_folder(path))
        row = self.conn.execute("SELECT id FROM files WHERE path=?", (path,)).fetchone()
        if row:
            sets = ", ".join(f"{k}=?" for k in fields)
            self.conn.execute(f"UPDATE files SET {sets} WHERE id=?", (*fields.values(), row["id"]))
            return row["id"]
        cols = ", ".join(fields)
        qs = ", ".join("?" for _ in fields)
        cur = self.conn.execute(f"INSERT INTO files ({cols}) VALUES ({qs})", tuple(fields.values()))
        return cur.lastrowid

    def update(self, fid: int, **fields: Any) -> None:
        fields = {k: v for k, v in fields.items() if k in FILE_COLS}
        if "path" in fields:
            fields.setdefault("name", Path(fields["path"]).name)
            fields.setdefault("folder", rel_folder(fields["path"]))
        if not fields:
            return
        with self.lock:
            # A different row may already hold the target path (stale entry); drop it.
            if "path" in fields:
                self.conn.execute("DELETE FROM files WHERE path=? AND id<>?", (fields["path"], fid))
            sets = ", ".join(f"{k}=?" for k in fields)
            self.conn.execute(f"UPDATE files SET {sets} WHERE id=?", (*fields.values(), fid))
            self.conn.commit()

    def get(self, fid: int) -> dict | None:
        with self.lock:
            r = self.conn.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
            return dict(r) if r else None

    def by_path(self, path: str) -> dict | None:
        with self.lock:
            r = self.conn.execute("SELECT * FROM files WHERE path=?", (path,)).fetchone()
            return dict(r) if r else None

    def by_inode(self, inode: int, size: int) -> dict | None:
        with self.lock:
            r = self.conn.execute("SELECT * FROM files WHERE inode=? AND size=?", (inode, size)).fetchone()
            return dict(r) if r else None

    def delete(self, fid: int) -> None:
        with self.lock:
            self.conn.execute("DELETE FROM files WHERE id=?", (fid,))
            self.conn.commit()

    def delete_path(self, fid: int, path: str) -> bool:
        with self.lock:
            result = self.conn.execute("DELETE FROM files WHERE id=? AND path=?", (fid, path))
            self.conn.commit()
            return bool(result.rowcount)

    def track_move(self, row: dict, path: str, private: bool) -> bool:
        with self.lock:
            result = self.conn.execute(
                "UPDATE OR IGNORE files SET path=?, name=?, folder=?, sensitive=MAX(sensitive, ?) "
                "WHERE id=? AND path=?",
                (path, Path(path).name, rel_folder(path), int(private), row["id"], row["path"]))
            self.conn.commit()
            return bool(result.rowcount)

    def all_paths(self) -> dict[str, dict]:
        with self.lock:
            return {
                r["path"]: dict(r)
                for r in self.conn.execute("SELECT id, path, inode, size, mtime FROM files")
            }

    def inbox(self) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(
                "SELECT * FROM files WHERE status='inbox' ORDER BY added_at DESC")]

    def to_summarize(self, limit: int, include_images: bool = False) -> list[dict]:
        kind = "" if include_images else "AND kind <> 'image' "
        with self.lock:
            return [dict(r) for r in self.conn.execute(
                f"SELECT * FROM files WHERE context_state=0 AND {DESCRIPTION_ELIGIBLE} AND NOT {WAITING_FOR_VISION} "
                f"{kind}ORDER BY note_revision DESC, coalesce(added_at, mtime) DESC, id LIMIT ?",
                (limit,))]

    def description_counts(self) -> dict[str, int]:
        with self.lock:
            row = self.conn.execute(
                f"SELECT count(*) FILTER (WHERE context_state=0 AND ({DESCRIPTION_ELIGIBLE})) remaining, "
                f"count(*) FILTER (WHERE context_state=0 AND ({DESCRIPTION_ELIGIBLE}) AND {WAITING_FOR_VISION}) waiting, "
                f"count(*) FILTER (WHERE context_state>0 AND ({DESCRIPTION_ELIGIBLE})) completed, "
                f"count(*) FILTER (WHERE context_state=2 AND ({DESCRIPTION_ELIGIBLE})) metadata_only, "
                f"count(*) FILTER (WHERE context_state=-1 AND ({DESCRIPTION_ELIGIBLE})) failed, "
                f"count(*) FILTER (WHERE NOT ({DESCRIPTION_ELIGIBLE})) kept_local FROM files"
            ).fetchone()
            return dict(row)

    def retry_descriptions(self) -> None:
        with self.lock:
            self.conn.execute(f"UPDATE files SET context_state=0 WHERE context_state=-1 AND {DESCRIPTION_ELIGIBLE}")
            self.conn.commit()

    def visual_counts(self) -> dict[str, int]:
        with self.lock:
            row = self.conn.execute(
                "SELECT count(*) FILTER (WHERE visual_state IN (0,2)) remaining, "
                "count(*) FILTER (WHERE visual_state=1) completed, "
                "count(*) FILTER (WHERE visual_state=-1) failed "
                f"FROM files WHERE {VISUAL_ELIGIBLE}"
            ).fetchone()
            return dict(row)

    def extraction_issues(self) -> list[dict]:
        with self.lock:
            return [dict(row) for row in self.conn.execute(
                f"SELECT id, path, name, folder, kind FROM files WHERE visual_state=-1 AND {VISUAL_ELIGIBLE} "
                "ORDER BY name COLLATE NOCASE")]

    def to_analyze(self, limit: int, metadata_only: bool = False) -> list[dict]:
        state = "visual_state=0 AND kind='image'" if metadata_only else "visual_state IN (0,2)"
        with self.lock:
            return [dict(r) for r in self.conn.execute(
                f"SELECT * FROM files WHERE {state} AND {VISUAL_ELIGIBLE} ORDER BY "
                "note_revision DESC, mtime DESC, id LIMIT ?", (limit,))]

    def save_visuals(self, row: dict, **fields: Any) -> bool:
        return self._finish_if_current(row, ("id", "path", "inode", "size", "mtime", "sensitive", "visual_state"), fields)

    def cached_visuals(self, digest: str, metadata_only: bool) -> dict | None:
        state = "visual_state IN (1,2)" if metadata_only else "visual_state=1"
        with self.lock:
            row = self.conn.execute(f"SELECT visual_analysis FROM files WHERE visual_digest=? AND {state} "
                                    "AND visual_analysis IS NOT NULL LIMIT 1", (digest,)).fetchone()
        return json.loads(row["visual_analysis"]) if row else None

    def finish_description(self, row: dict, **fields: Any) -> bool:
        """Ignore an answer if the file was moved, replaced, or changed while it was in flight."""
        signature = ("id", "path", "inode", "size", "mtime", "text_excerpt", "visual_text", "visual_state",
                     "sensitive", "context_state", "note_revision", "keep_on_mac")
        return self._finish_if_current(row, signature, fields)

    def _finish_if_current(self, row: dict, signature: tuple[str, ...], fields: dict) -> bool:
        changes = ", ".join(f"{key}=?" for key in fields)
        match = " AND ".join(f"{key} IS ?" for key in signature)
        with self.lock:
            result = self.conn.execute(f"UPDATE files SET {changes} WHERE {match}",
                                       (*fields.values(), *(row[key] for key in signature)))
            self.conn.commit()
            return bool(result.rowcount)

    # ---- search ----------------------------------------------------------
    @staticmethod
    def search_words(text: str) -> list[str]:
        words = [w for w in re.findall(r"[\w][\w\-\.]*", text.lower()) if len(w) > 1]
        stop = {"the", "a", "an", "of", "for", "and", "or", "to", "in", "on", "my", "me", "i", "is",
                "it", "that", "which", "file", "files", "where", "find", "about", "with", "from", "was"}
        words = [w for w in words if w not in stop] or words
        return list(dict.fromkeys(words))[:24]

    def same_title(self, title: str, limit: int = 5, public_only: bool = False) -> list[dict]:
        if not title or len(title) < 6:
            return []
        with self.lock:
            public = "AND sensitive=0 AND note_private=0 AND keep_on_mac=0 " if public_only else ""
            return [dict(r) for r in self.conn.execute(
                "SELECT * FROM files WHERE lower(title)=lower(?) AND instr('/' || folder || '/', '/_old-versions/')=0 "
                f"{public}ORDER BY mtime DESC LIMIT ?", (title, limit))]

    def search(self, text: str, limit: int = 30, folder_hint: str = "", exclude_old: bool = False,
               public_only: bool = False, filters: SearchFilters | None = None) -> list[dict]:
        filters = parse_search(text) if filters is None else filters
        words = self.search_words(filters.text)
        if not words and not filters.active:
            return []
        terms = [f'"{word}"*' for word in words]
        args: list[Any] = []
        if terms:
            excerpt = "snippet(files_fts, 4, '', '', ' … ', 24)"
            if not public_only:
                excerpt = ("CASE WHEN length(coalesce(f.text_excerpt,'')) <= 80 AND length(f.visual_text)>0 "
                           f"THEN snippet(files_fts, 8, '', '', ' … ', 24) ELSE {excerpt} END")
            sql = (
                "SELECT f.*, bm25(files_fts, 6.0, 5.0, 3.0, 4.0, 1.0, 2.0, 1.0, 6.0, 2.0, 4.0, 2.0, 8.0) AS score, "
                f"{excerpt} AS excerpt FROM files_fts JOIN files f ON f.id = files_fts.rowid WHERE files_fts MATCH ? "
            )
            args.append(" OR ".join(terms))
        else:
            sql = "SELECT f.* FROM files f WHERE 1=1 "
        if exclude_old:
            sql += "AND instr('/' || f.folder || '/', '/_old-versions/')=0 "
        if public_only:
            sql += "AND f.sensitive=0 AND f.note_private=0 AND f.keep_on_mac=0 "
        for column, value in (("kind", filters.kind), ("ext", filters.extension), ("country", filters.country)):
            if value:
                sql += f"AND f.{column}=? "
                args.append(value)
        if filters.start_date:
            date_field = ("substr(f.captured_at,1,10)" if filters.kind == "image" else
                          "coalesce(substr(f.captured_at,1,10), date(f.mtime,'unixepoch','localtime'))")
            sql += f"AND {date_field} >= ? AND {date_field} < ? "
            args.extend((filters.start_date, filters.end_date))
        if folder_hint:
            sql += "AND f.folder LIKE ? "
            args.append(f"%{folder_hint}%")
        sql += "ORDER BY instr('/' || f.folder || '/', '/_old-versions/') > 0, "
        if terms:
            sql += ("CASE WHEN lower(?) IN (lower(f.name), lower(f.title), lower(f.origin_name)) THEN 0 ELSE 1 END, "
                    "f.id NOT IN (SELECT rowid FROM files_fts WHERE files_fts MATCH ?), ")
            args.extend((text.strip(), " AND ".join(terms)))
            if "poster" in words or "posters" in words:
                sql += ("lower(coalesce(f.doc_type,'') || ' ' || f.name) NOT LIKE '%poster%' "
                        "AND f.kind<>'image' AND lower(coalesce(f.doc_type,'')) NOT IN ('presentation', 'slides'), ")
            sql += "f.id NOT IN (SELECT rowid FROM files_fts WHERE files_fts MATCH ?), "
            args.append("{name title origin_name} : (" + " OR ".join(terms) + ")")
            sql += "score LIMIT ?"
        else:
            sql += "coalesce(f.captured_at, datetime(f.mtime, 'unixepoch','localtime')) DESC, f.id LIMIT ?"
        args.append(limit)
        with self.lock:
            try:
                rows = [dict(r) for r in self.conn.execute(sql, args)]
            except sqlite3.OperationalError:
                rows = []
        return rows

    def recent_files(self, limit: int = 50) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(
                "SELECT * FROM files WHERE added_at IS NOT NULL ORDER BY added_at DESC LIMIT ?", (limit,))]

    # ---- events / usage --------------------------------------------------
    def begin_moves(self, operation: dict) -> int:
        with self.lock, self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            if self.conn.execute("SELECT 1 FROM pending_moves").fetchone():
                raise ValueError("An interrupted move needs to be recovered first")
            return self.conn.execute("INSERT INTO pending_moves(operation) VALUES (?)",
                                     (json.dumps(operation),)).lastrowid

    def pending_moves(self) -> list[tuple[int, dict]]:
        with self.lock:
            return [(r["id"], json.loads(r["operation"])) for r in self.conn.execute("SELECT * FROM pending_moves")]

    def cancel_moves(self, oid: int) -> None:
        with self.lock, self.conn:
            self.conn.execute("DELETE FROM pending_moves WHERE id=?", (oid,))

    def finish_moves(self, oid: int, operation: dict) -> int:
        """Publish the disk changes, the file rows, and the history entry together."""
        steps = operation["steps"]
        moves = [(step["source"], step["destination"]) for step in steps]
        with self.lock, self.conn:
            for step, (src, dst) in zip(steps, moves):
                row = self.conn.execute("SELECT id, inode FROM files WHERE path=?", (src,)).fetchone()
                if row and row["inode"] == step["identity"][1]:
                    self.conn.execute("DELETE FROM files WHERE path=? AND id<>?", (dst, row["id"]))
                    self.conn.execute("UPDATE files SET path=?, name=?, folder=? WHERE id=?",
                                      (dst, Path(dst).name, rel_folder(dst), row["id"]))
            restored_path = None
            if operation["kind"] == "undone":
                target = moves[0][1]
                fid = operation["file_id"]
                if operation["previous_status"] and fid:
                    self.conn.execute("UPDATE files SET status=? WHERE id=? AND path=?",
                                      (operation["previous_status"], fid, target))
                if Path(target).parent == ROOT:
                    signature = ":".join(map(str, steps[0]["identity"]))
                    self.conn.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", ("skip:" + target, signature))
                self.conn.execute("UPDATE events SET undone=1 WHERE id=?", (operation["undo_event"],))
                restored_path = target
                moves = []
            else:
                fid = self._upsert(moves[-1][1], operation["fields"] | {"inode": steps[-1]["identity"][1]})
            identities = [step["identity"] for step in steps] if moves else []
            cur = self.conn.execute(
                "INSERT INTO events (ts, kind, file_id, title, message, moves, move_identities, reverses_event_id, "
                "restored_path) VALUES (?,?,?,?,?,?,?,?,?)",
                (time.time(), operation["kind"], fid, operation["title"], operation["message"],
                 json.dumps(moves), json.dumps(identities), operation.get("undo_event"), restored_path))
            self.conn.execute("DELETE FROM pending_moves WHERE id=?", (oid,))
            return cur.lastrowid

    def events(self, after: int = 0, limit: int = 100) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT e.*, f.path AS current_path FROM events e LEFT JOIN files f ON f.id=e.file_id "
                "WHERE e.id>? ORDER BY e.id DESC LIMIT ?", (after, limit)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["moves"] = json.loads(d["moves"] or "[]")
            current = d.pop("current_path")
            d["can_undo"] = bool(not d["undone"] and d["moves"] and current == d["moves"][-1][1])
            out.append(d)
        return out

    def last_event_id(self) -> int:
        with self.lock:
            return self.conn.execute("SELECT coalesce(max(id), 0) FROM events").fetchone()[0]

    def event(self, eid: int) -> dict | None:
        with self.lock:
            r = self.conn.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["moves"] = json.loads(d["moves"] or "[]")
        d["move_identities"] = json.loads(d["move_identities"] or "[]")
        return d

    def add_usage(self, purpose: str, tin: int, tout: int, cost: float | None, *,
                  provider: str, model: str, elapsed_ms: int) -> None:
        with self.lock, self.conn:
            self.conn.execute(
                "INSERT INTO usage(ts,purpose,input_tokens,output_tokens,cost,provider,model,elapsed_ms) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (time.time(), purpose, tin, tout, cost, provider, model, elapsed_ms))

    def usage_totals(self, since: float = 0) -> dict:
        with self.lock:
            row = self.conn.execute(
                "SELECT count(*) calls, COALESCE(sum(input_tokens),0) input_tokens, "
                "COALESCE(sum(output_tokens),0) output_tokens, COALESCE(sum(cost),0) cost_usd, "
                "count(*) FILTER (WHERE cost IS NULL) unpriced_calls FROM usage WHERE ts>=?", (since,)).fetchone()
        return dict(row) | {"cost_usd": round(row["cost_usd"], 6)}

    def usage_breakdown(self) -> list[dict]:
        with self.lock:
            return [dict(row) for row in self.conn.execute(
                "SELECT coalesce(provider,'historical') provider, coalesce(model,'') model, purpose, "
                "count(*) calls, sum(input_tokens) input_tokens, sum(output_tokens) output_tokens, "
                "sum(cost) cost_usd, count(*) FILTER (WHERE cost IS NULL) unpriced_calls, "
                "round(avg(elapsed_ms)) average_ms, count(elapsed_ms) timed_calls "
                "FROM usage GROUP BY 1,2,3 ORDER BY calls DESC"
            )]

    def index_workload(self) -> dict:
        with self.lock:
            entries = [dict(row) for row in self.conn.execute(
                f"""SELECT kind, count(*) files, coalesce(sum(size),0) indexed_bytes,
                    count(*) FILTER (WHERE {DESCRIPTION_ELIGIBLE} AND context_state=0) queued,
                    count(*) FILTER (WHERE {DESCRIPTION_ELIGIBLE} AND context_state=0
                        AND kind='image' AND visual_state>=0) image_candidates,
                    count(*) FILTER (WHERE {VISUAL_ELIGIBLE} AND visual_state IN (0,2)) extraction_queue,
                    count(*) FILTER (WHERE NOT ({DESCRIPTION_ELIGIBLE})) kept_local
                FROM files GROUP BY kind ORDER BY files DESC"""
            )]
        names = ("files", "indexed_bytes", "queued", "image_candidates", "extraction_queue", "kept_local")
        return {name: sum(entry[name] for entry in entries) for name in names} | {"by_kind": entries}

    def counts(self) -> dict:
        with self.lock:
            r = self.conn.execute(
                "SELECT COUNT(*) n, SUM(status='inbox') inbox, SUM(summarized=1) summarized FROM files").fetchone()
        return {"indexed": r["n"], "inbox": r["inbox"] or 0, "summarized": r["summarized"] or 0}

    def kv_get(self, k: str, default: str | None = None) -> str | None:
        with self.lock:
            r = self.conn.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return r["v"] if r else default

    def kv_set(self, k: str, v: str) -> None:
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (k, v))
            self.conn.commit()
