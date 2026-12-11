"""SQLite storage. Thread-safe through one lock."""
import sqlite3
import threading

LOCK = threading.RLock()
conn = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, name TEXT, username TEXT, joined INTEGER,
  premium_until INTEGER DEFAULT 0, credits INTEGER DEFAULT 100, credits_reset INTEGER DEFAULT 0,
  bonus INTEGER DEFAULT 0, banned INTEGER DEFAULT 0, referred_by INTEGER,
  sent INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, accepted INTEGER DEFAULT 0,
  welcome TEXT, autoreply TEXT, warned INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS channels(
  chat_id INTEGER PRIMARY KEY, title TEXT, owner_id INTEGER, dm_on INTEGER DEFAULT 1,
  auto_accept INTEGER DEFAULT 0, added INTEGER, link TEXT);
CREATE TABLE IF NOT EXISTS pending(
  chat_id INTEGER, user_id INTEGER, user_chat_id INTEGER, ts INTEGER, status TEXT DEFAULT 'pending',
  name TEXT, username TEXT, req_ts INTEGER,
  PRIMARY KEY(chat_id, user_id));
CREATE TABLE IF NOT EXISTS orders(
  id TEXT PRIMARY KEY, user_id INTEGER, days INTEGER, amount INTEGER, mode TEXT,
  utr TEXT, status TEXT, created INTEGER, proof TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS codes(code TEXT PRIMARY KEY, days INTEGER, used_by INTEGER, used_at INTEGER);
CREATE TABLE IF NOT EXISTS dm_sources(user_id INTEGER PRIMARY KEY, owner_id INTEGER, ts INTEGER);
CREATE TABLE IF NOT EXISTS accounts(
  owner_id INTEGER PRIMARY KEY, phone TEXT, session TEXT, tg_user_id INTEGER,
  tg_name TEXT, tg_username TEXT, added INTEGER);
"""


def init(path):
    global conn
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    with LOCK:
        conn.executescript(SCHEMA)
        # migration: older databases have no channels.link column
        cols = {r[1] for r in conn.execute("PRAGMA table_info(channels)").fetchall()}
        if "link" not in cols:
            conn.execute("ALTER TABLE channels ADD COLUMN link TEXT")
        # migration: older databases have no requester name/date columns
        pcols = {r[1] for r in conn.execute("PRAGMA table_info(pending)").fetchall()}
        for col, decl in (("name", "TEXT"), ("username", "TEXT"), ("req_ts", "INTEGER")):
            if col not in pcols:
                conn.execute(f"ALTER TABLE pending ADD COLUMN {col} {decl}")


def q(sql, args=()):
    with LOCK:
        return conn.execute(sql, args).fetchall()


def one(sql, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def run(sql, args=()):
    with LOCK:
        return conn.execute(sql, args).rowcount
