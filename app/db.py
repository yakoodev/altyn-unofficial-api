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
    issued_at INTEGER,                     -- set once handed out; a code is issued only once
    issued_to TEXT                         -- who may ask for it again (hash of API key + request id)
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS transfers (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at INTEGER NOT NULL,
    phone      TEXT NOT NULL,
    amount     TEXT NOT NULL,             -- rubles as a decimal string
    status     TEXT NOT NULL,             -- pending | confirmed | submitted | needs_step | rejected | expired | failed
    result     TEXT,                      -- last mini-app response (json)
    updated_at INTEGER
);
"""


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        if "issued_to" not in [r["name"] for r in self.conn.execute("PRAGMA table_info(codes)")]:
            self.conn.execute("ALTER TABLE codes ADD COLUMN issued_to TEXT")  # databases before v0.1.3

    def get(self, k: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return row["v"] if row else default

    def set(self, k: str, v: str) -> None:
        self.conn.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    def keys(self, prefix: str) -> list[str]:
        return [r["k"] for r in self.conn.execute("SELECT k FROM kv WHERE k LIKE ? ORDER BY k", (prefix + "%",))]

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

    def add_transfer(self, phone: str, amount: str) -> int:
        now = int(time.time())
        cur = self.conn.execute(
            "INSERT INTO transfers(created_at, phone, amount, status, updated_at) VALUES(?,?,?,?,?)",
            (now, phone, amount, "pending", now))
        return int(cur.lastrowid)

    def transfers(self, limit: int = 10, status: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM transfers", []
        if status:
            sql += " WHERE status=?"
            args.append(status)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def transfer(self, tid: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM transfers WHERE id=?", (tid,)).fetchone()
        return dict(row) if row else None

    def set_transfer(self, tid: int, status: str, result: str | None = None, expect: str | None = None) -> bool:
        """Update status; with `expect`, only if the current status matches (no double confirm)."""
        sql = "UPDATE transfers SET status=?, result=COALESCE(?, result), updated_at=? WHERE id=?"
        args: list = [status, result, int(time.time()), tid]
        if expect:
            sql += " AND status=?"
            args.append(expect)
        return self.conn.execute(sql, args).rowcount == 1

    def add_code(self, msg_id: int, at: int, code: str) -> None:
        self.conn.execute("INSERT OR IGNORE INTO codes(msg_id,at,code) VALUES(?,?,?)", (msg_id, at, code))

    def take_code(self, since: int, ttl: int, to: str | None = None) -> dict | None:
        """Newest unissued code newer than `since` and younger than ttl; marks it issued (to `to`)."""
        now = int(time.time())
        row = self.conn.execute(
            "SELECT * FROM codes WHERE issued_at IS NULL AND at >= ? AND at >= ? ORDER BY at DESC LIMIT 1",
            (since, now - ttl),
        ).fetchone()
        if not row:
            return None
        cur = self.conn.execute("UPDATE codes SET issued_at=?, issued_to=? WHERE msg_id=? AND issued_at IS NULL",
                                (now, to, row["msg_id"]))
        return dict(row) if cur.rowcount == 1 else None

    def repeat_code(self, since: int, window: int, to: str) -> dict | None:
        """The code already handed out to `to` in the last `window` seconds."""
        row = self.conn.execute(
            "SELECT * FROM codes WHERE issued_to=? AND issued_at >= ? AND at >= ? ORDER BY at DESC LIMIT 1",
            (to, int(time.time()) - window, since),
        ).fetchone()
        return dict(row) if row else None
