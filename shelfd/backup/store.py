"""What Shelf knows about each file it may back up."""
from __future__ import annotations

from ..db import DB

SCHEMA = """
CREATE TABLE IF NOT EXISTS backup_files (
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,
    place TEXT NOT NULL,                      -- where it belongs in Keeps, such as Downloads/College/a.pdf
    inode INTEGER NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    seen_at REAL NOT NULL,                    -- when this version was first seen
    digest TEXT NOT NULL DEFAULT '',          -- SHA-256 of this version
    checked INTEGER NOT NULL DEFAULT 0,       -- 1 once this version was checked for private content
    check_at REAL NOT NULL DEFAULT 0,
    private TEXT NOT NULL DEFAULT '',         -- why it stays on this Mac
    choice TEXT NOT NULL DEFAULT '',          -- '' | keep | back_up, from the person
    remote_place TEXT NOT NULL DEFAULT '',    -- what Keeps has confirmed
    remote_digest TEXT NOT NULL DEFAULT '',
    backed_up_at REAL NOT NULL DEFAULT 0,
    urgent INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    retry_at REAL NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS backup_gone (place TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS backup_rules (path TEXT PRIMARY KEY, inode INTEGER NOT NULL, choice TEXT NOT NULL);
"""

SOURCE = "backup_files b LEFT JOIN files f ON f.path=b.path"
KEPT = """(b.choice='keep' OR (b.choice<>'back_up' AND (b.private<>'' OR coalesce(f.sensitive, 0)
    OR coalesce(f.note_private, 0) OR coalesce(f.keep_on_mac, 0))))"""
DONE = "(b.digest<>'' AND b.digest=b.remote_digest)"
STATE = f"CASE WHEN {KEPT} THEN 'kept' WHEN {DONE} THEN 'done' WHEN b.error<>'' THEN 'failed' ELSE 'waiting' END"
NEW_VERSION = {"digest": "", "checked": 0, "check_at": 0, "private": "", "attempts": 0, "retry_at": 0, "error": ""}


class BackupStore:
    def __init__(self, db: DB):
        self.db = db
        with db.lock, db.conn:
            db.conn.executescript(SCHEMA)

    def rows(self, sql: str, *args) -> list[dict]:
        with self.db.lock:
            return [dict(row) for row in self.db.conn.execute(sql, args)]

    def write(self, *statements: tuple) -> int:
        """Apply the statements together. Returns how many rows the last one changed."""
        changed = 0
        with self.db.lock, self.db.conn:
            for sql, *args in statements:
                changed = self.db.conn.execute(sql, args).rowcount
        return changed

    def update(self, row_id: int, **fields) -> int:
        return self.write((f"UPDATE backup_files SET {', '.join(f'{key}=?' for key in fields)} WHERE id=?",
                           *fields.values(), row_id))

    def update_version(self, row: dict, **fields) -> bool:
        """Ignore a result for a version that has since changed."""
        return bool(self.write((
            f"UPDATE backup_files SET {', '.join(f'{key}=?' for key in fields)} "
            "WHERE id=? AND inode=? AND size=? AND mtime_ns=?",
            *fields.values(), row["id"], row["inode"], row["size"], row["mtime_ns"])))

    def under(self, folder: str, columns: str = "b.path") -> list[dict]:
        # A range on the unique index. "0" is the character after "/".
        return self.rows(f"SELECT {columns} FROM {SOURCE} WHERE b.path>=? AND b.path<?", folder + "/", folder + "0")

    def totals(self) -> dict[str, dict]:
        found = {row["state"]: row for row in self.rows(
            f"SELECT {STATE} state, count(*) files, coalesce(sum(b.size), 0) bytes FROM {SOURCE} GROUP BY 1")}
        return {state: {"files": found[state]["files"], "bytes": found[state]["bytes"]} if state in found
                else {"files": 0, "bytes": 0} for state in ("done", "waiting", "kept", "failed")}
