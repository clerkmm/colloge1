import sqlite3
import threading
import time

LOCK = threading.RLock()
conn = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY,
  name TEXT,
  username TEXT,
  joined INTEGER,
  premium_until INTEGER DEFAULT 0,
  credits INTEGER DEFAULT 100,
  credits_reset INTEGER DEFAULT 0,
  banned INTEGER DEFAULT 0,
  sent INTEGER DEFAULT 0,
  failed INTEGER DEFAULT 0,
  accepted INTEGER DEFAULT 0,
  welcome TEXT
);
CREATE TABLE IF NOT EXISTS channels(
  chat_id INTEGER PRIMARY KEY,
  title TEXT,
  owner_id INTEGER,
  dm_on INTEGER DEFAULT 1,
  auto_accept INTEGER DEFAULT 0,
  added INTEGER
);
CREATE TABLE IF NOT EXISTS pending(
  chat_id INTEGER,
  user_id INTEGER,
  user_chat_id INTEGER,
  ts INTEGER,
  status TEXT DEFAULT 'pending',
  PRIMARY KEY(chat_id, user_id)
);
CREATE TABLE IF NOT EXISTS orders(
  id TEXT PRIMARY KEY,
  user_id INTEGER,
  days INTEGER,
  amount INTEGER,
  mode TEXT,
  utr TEXT,
  status TEXT,
  created INTEGER,
  proof_file_id TEXT
);
"""

def init(path="bot.db"):
    global conn
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    with LOCK:
        conn.executescript(SCHEMA)

def q(sql, params=(), one=False):
    with LOCK:
        cur = conn.execute(sql, params)
        if one:
            return cur.fetchone()
        return cur.fetchall()

def ensure_user(uid, name="", username=""):
    now = int(time.time())
    week_sec = 7 * 86400
    with LOCK:
        u = q("SELECT * FROM users WHERE id=?", (uid,), one=True)
        if not u:
            q(
                "INSERT INTO users(id, name, username, joined, credits, credits_reset) VALUES(?,?,?,?,100,?)",
                (uid, name, username, now, now + week_sec),
            )
            u = q("SELECT * FROM users WHERE id=?", (uid,), one=True)
        else:
            if name or username:
                q("UPDATE users SET name=?, username=? WHERE id=?", (name or u["name"], username or u["username"], uid))
            if now >= (u["credits_reset"] or 0):
                q("UPDATE users SET credits=100, credits_reset=? WHERE id=?", (now + week_sec, uid))
                u = q("SELECT * FROM users WHERE id=?", (uid,), one=True)
        return dict(u)

def is_premium(uid):
    u = ensure_user(uid)
    return (u["premium_until"] or 0) > int(time.time())

def grant_premium(uid, days):
    now = int(time.time())
    with LOCK:
        u = ensure_user(uid)
        base = max(now, u["premium_until"] or 0)
        new_until = base + int(days * 86400)
        q("UPDATE users SET premium_until=? WHERE id=?", (new_until, uid))
        return new_until

def revoke_premium(uid):
    with LOCK:
        q("UPDATE users SET premium_until=0 WHERE id=?", (uid,))
