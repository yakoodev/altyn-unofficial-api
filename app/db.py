"""SQLite storage: operations, balance, 3DS codes, reader cursor."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS operations (
    msg_id        INTEGER PRIMARY KEY,
    at            INTEGER NOT NULL,
    kind          TEXT NOT NULL,          -- deposit | debit
    amount_kop    INTEGER NOT NULL,
    balance_after INTEGER,
    merchant      TEXT,
    last4         TEXT,
    orig_amount   REAL,
    orig_currency TEXT,
    raw_text      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS codes (
    msg_id    INTEGER PRIMARY KEY,
    at        INTEGER NOT NULL,
    code      TEXT NOT NULL,
    issued_at INTEGER                      -- set once handed out; a code is issued only once
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def get(self, k: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return row["v"] if row else default

    def set(self, k: str, v: str) -> None:
        self.conn.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    def delete(self, k: str) -> None:
        self.conn.execute("DELETE FROM kv WHERE k=?", (k,))

    def add_operation(self, **op) -> None:
        cols = ",".join(op)
        self.conn.execute(
            f"INSERT OR IGNORE INTO operations({cols}) VALUES({','.join('?' * len(op))})", tuple(op.values())
        )

    def operations(self, limit: int, since: int | None) -> list[dict]:
        sql, args = "SELECT * FROM operations", []
        if since:
            sql += " WHERE at >= ?"
            args.append(since)
        sql += " ORDER BY at DESC, msg_id DESC LIMIT ?"
        args.append(limit)
        return [dict(r) for r in self.conn.execute(sql, args)]

    def add_code(self, msg_id: int, at: int, code: str) -> None:
        self.conn.execute("INSERT OR IGNORE INTO codes(msg_id,at,code) VALUES(?,?,?)", (msg_id, at, code))

    def take_code(self, since: int, ttl: int) -> dict | None:
        """Newest unissued code newer than `since` and younger than ttl; marks it issued."""
        now = int(time.time())
        row = self.conn.execute(
            "SELECT * FROM codes WHERE issued_at IS NULL AND at >= ? AND at >= ? ORDER BY at DESC LIMIT 1",
            (since, now - ttl),
        ).fetchone()
        if not row:
            return None
        cur = self.conn.execute("UPDATE codes SET issued_at=? WHERE msg_id=? AND issued_at IS NULL", (now, row["msg_id"]))
        return dict(row) if cur.rowcount == 1 else None
