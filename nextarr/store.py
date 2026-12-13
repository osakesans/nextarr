"""SQLite state: log, approvals, search history, availability cache."""
import json
import os
import sqlite3
import threading
import time

from . import config

_lock = threading.RLock()
_conn = None
_last_prune = 0.0
LOG_KEEP_DAYS = 90


def db():
    global _conn
    if _conn is None:
        os.makedirs(config.CONFIG_DIR, exist_ok=True)
        _conn = sqlite3.connect(os.path.join(config.CONFIG_DIR, "nextarr.db"),
                                check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.executescript("""
        CREATE TABLE IF NOT EXISTS log(ts REAL, level TEXT, msg TEXT);
        CREATE INDEX IF NOT EXISTS log_ts ON log(ts);
        CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY, created REAL, expires REAL,
            token TEXT, status TEXT, payload TEXT);
        CREATE TABLE IF NOT EXISTS searches(episode_id INTEGER PRIMARY KEY, ts REAL);
        CREATE TABLE IF NOT EXISTS first_searches(episode_id INTEGER PRIMARY KEY, ts REAL);
        CREATE TABLE IF NOT EXISTS availability(series_id INTEGER, season INTEGER, ts REAL,
            available INTEGER, PRIMARY KEY(series_id, season));
        CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS viewer_starts(tvdb_id INTEGER, user TEXT, name TEXT, season INTEGER, ts REAL,
            PRIMARY KEY(tvdb_id, user));
        CREATE TABLE IF NOT EXISTS waiting(tvdb_id INTEGER, user TEXT, name TEXT, season INTEGER,
            episode INTEGER, ts REAL, notified INTEGER DEFAULT 0, PRIMARY KEY(tvdb_id, user));
        """)
    return _conn


def log(msg, level="info"):
    global _last_prune
    with _lock:
        now = time.time()
        db().execute("INSERT INTO log VALUES(?,?,?)", (now, level, msg))
        if now - _last_prune > 3600:  # old lines are pruned once an hour, not on every line
            db().execute("DELETE FROM log WHERE ts < ?", (now - LOG_KEEP_DAYS * 86400,))
            _last_prune = now
        db().commit()
    print(f"[{level}] {msg}", flush=True)


def recent_log(limit=200, level=None):
    with _lock:
        if level:
            q = db().execute("SELECT * FROM log WHERE level=? ORDER BY ts DESC LIMIT ?", (level, limit))
        else:
            q = db().execute("SELECT * FROM log ORDER BY ts DESC LIMIT ?", (limit,))
        return [dict(r) for r in q]


def count_log_since(level, since):
    with _lock:
        return db().execute("SELECT COUNT(*) FROM log WHERE level=? AND ts>=?", (level, since)).fetchone()[0]


def kv_get(key, default=None):
    with _lock:
        r = db().execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else default


def kv_set(key, value):
    with _lock:
        db().execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (key, json.dumps(value)))
        db().commit()


def protected_series():
    """TVDB ids of series marked by hand as never to be deleted."""
    return set(kv_get("protected_series", []))


def set_protected(tvdb_id, on):
    ids = protected_series()
    (ids.add if on else ids.discard)(int(tvdb_id))
    kv_set("protected_series", sorted(ids))


def viewer_starts():
    with _lock:
        return [dict(r) for r in db().execute("SELECT * FROM viewer_starts")]


def set_viewer_start(tvdb_id, name, season):
    with _lock:
        db().execute("INSERT OR REPLACE INTO viewer_starts VALUES(?,?,?,?,?)",
                     (tvdb_id, name.lower(), name, season, time.time()))
        db().commit()


def clear_viewer_start(tvdb_id, user):
    with _lock:
        db().execute("DELETE FROM viewer_starts WHERE tvdb_id=? AND user=?", (tvdb_id, user.lower()))
        db().commit()


def waiting():
    """Viewers who have seen everything that had aired and wait for more: (tvdb id, user) -> row."""
    with _lock:
        return {(r["tvdb_id"], r["user"]): dict(r) for r in db().execute("SELECT * FROM waiting")}


def set_waiting(tvdb_id, name, pos, ts):
    """Remember where a viewer stopped. A new position starts over without a sent notification."""
    with _lock:
        db().execute("""INSERT INTO waiting VALUES(?,?,?,?,?,?,0)
            ON CONFLICT(tvdb_id, user) DO UPDATE SET name=excluded.name, ts=excluded.ts,
              notified=CASE WHEN season=excluded.season AND episode=excluded.episode THEN notified ELSE 0 END,
              season=excluded.season, episode=excluded.episode""",
                     (tvdb_id, name.lower(), name, pos[0], pos[1], ts))
        db().commit()


def clear_waiting(tvdb_id, user):
    with _lock:
        db().execute("DELETE FROM waiting WHERE tvdb_id=? AND user=?", (tvdb_id, user.lower()))
        db().commit()


def mark_waiting_notified(tvdb_id, user, season):
    with _lock:
        db().execute("UPDATE waiting SET notified=? WHERE tvdb_id=? AND user=?", (season, tvdb_id, user.lower()))
        db().commit()


def deleted_before(ts):
    """(series title, SxxEyy) of every episode logged as deleted before ts."""
    import re
    with _lock:
        rows = db().execute("SELECT msg FROM log WHERE level='delete' AND ts<?", (ts,)).fetchall()
    out = set()
    for (m,) in rows:
        hit = re.match(r"Deleted (.+) (S\d+E\d+) \(", m)
        if hit:
            out.add((hit.group(1), hit.group(2)))
    return out


def search_times():
    """episode id -> time of the last search Nextarr started for it."""
    with _lock:
        return {r[0]: r[1] for r in db().execute("SELECT episode_id, ts FROM searches")}


def mark_searched(ids):
    with _lock:
        now = time.time()
        db().executemany("INSERT OR REPLACE INTO searches VALUES(?,?)", [(i, now) for i in ids])
        db().executemany("INSERT OR IGNORE INTO first_searches VALUES(?,?)", [(i, now) for i in ids])
        db().commit()


def first_search_times():
    """episode id -> when Nextarr first searched for it since it was last missing."""
    with _lock:
        return {r[0]: r[1] for r in db().execute("SELECT episode_id, ts FROM first_searches")}


def forget_first_searches(ids):
    """The episodes have a file now: a later search starts the clock again."""
    if ids:
        with _lock:
            db().executemany("DELETE FROM first_searches WHERE episode_id=?", [(i,) for i in ids])
            db().commit()


def availability(series_id, season):
    with _lock:
        r = db().execute("SELECT ts, available FROM availability WHERE series_id=? AND season=?",
                         (series_id, season)).fetchone()
        return (r[0], bool(r[1])) if r else (0, None)


def set_availability(series_id, season, available):
    with _lock:
        db().execute("INSERT OR REPLACE INTO availability VALUES(?,?,?,?)",
                     (series_id, season, time.time(), int(available)))
        db().commit()


def unavailable_seasons():
    """(series id, season) pairs whose last availability check found no usable release."""
    with _lock:
        return {(r[0], r[1]) for r in db().execute("SELECT series_id, season FROM availability WHERE available=0")}


def create_approval(token, payload, expiry_days):
    with _lock:
        now = time.time()
        cur = db().execute("INSERT INTO approvals(created, expires, token, status, payload) VALUES(?,?,?,?,?)",
                           (now, now + expiry_days * 86400, token, "pending", json.dumps(payload)))
        db().commit()
        return cur.lastrowid


def _expire():
    cur = db().execute("UPDATE approvals SET status='expired' WHERE status='pending' AND expires<?", (time.time(),))
    if cur.rowcount:
        db().commit()


def _approval(row):
    d = dict(row)
    d["payload"] = json.loads(d["payload"])
    return d


def approvals(status=None):
    with _lock:
        _expire()
        if status:
            q = db().execute("SELECT * FROM approvals WHERE status=? ORDER BY id DESC", (status,))
        else:
            q = db().execute("SELECT * FROM approvals ORDER BY id DESC LIMIT 50")
        return [_approval(r) for r in q]


def count_approvals(status):
    with _lock:
        _expire()
        return db().execute("SELECT COUNT(*) FROM approvals WHERE status=?", (status,)).fetchone()[0]


def get_approval(aid):
    with _lock:
        _expire()
        r = db().execute("SELECT * FROM approvals WHERE id=?", (aid,)).fetchone()
        return _approval(r) if r else None


def set_approval_status(aid, status):
    with _lock:
        db().execute("UPDATE approvals SET status=? WHERE id=?", (status, aid))
        db().commit()


def supersede_approval(aid):
    """Mark a still pending approval as expired (a newer plan replaces it). False if it was already claimed."""
    with _lock:
        cur = db().execute("UPDATE approvals SET status='expired' WHERE id=? AND status='pending'", (aid,))
        db().commit()
        return cur.rowcount == 1


def claim_approval(aid):
    """Move a pending approval to running. True only for the one caller that got it."""
    with _lock:
        _expire()
        cur = db().execute("UPDATE approvals SET status='running' WHERE id=? AND status='pending'", (aid,))
        db().commit()
        return cur.rowcount == 1


def fail_interrupted_approvals():
    """An approval still running at startup was cut off by a restart: it must not stay running forever."""
    with _lock:
        ids = [r[0] for r in db().execute("SELECT id FROM approvals WHERE status='running'")]
        if ids:
            db().execute("UPDATE approvals SET status='failed' WHERE status='running'")
            db().commit()
        return ids
