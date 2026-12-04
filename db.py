"""SQLite: foydalanuvchilar, premium muddati, natijalar."""
import sqlite3, time
from contextlib import closing
from pathlib import Path

DB_PATH = Path(__file__).parent / "bot.db"
DAY = 86400


def _run(sql, args=(), one=False, many=False):
    with closing(sqlite3.connect(DB_PATH)) as c:
        c.row_factory = sqlite3.Row
        cur = c.execute(sql, args)
        c.commit()
        if one:
            return cur.fetchone()
        if many:
            return cur.fetchall()


def init():
    _run("""CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY, name TEXT, username TEXT,
        premium_until INTEGER DEFAULT 0, joined INTEGER)""")
    _run("""CREATE TABLE IF NOT EXISTS results(
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, title TEXT,
        score INTEGER, total INTEGER, ts INTEGER)""")
    _run("CREATE TABLE IF NOT EXISTS starts(user_id INTEGER, day TEXT, n INTEGER, PRIMARY KEY(user_id, day))")


def upsert_user(uid, name, username):
    _run("""INSERT INTO users(id,name,username,joined) VALUES(?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET name=excluded.name, username=excluded.username""",
         (uid, name, username or "", int(time.time())))


def premium_until(uid) -> int:
    r = _run("SELECT premium_until FROM users WHERE id=?", (uid,), one=True)
    return r["premium_until"] if r else 0


def is_premium(uid) -> bool:
    return premium_until(uid) > time.time()


def grant(uid, days) -> int:
    """Premiumni uzaytiradi (amaldagisi tugamagan bo'lsa, ustiga qo'shadi)."""
    upsert_user_if_missing(uid)
    until = int(max(time.time(), premium_until(uid)) + days * DAY)
    _run("UPDATE users SET premium_until=? WHERE id=?", (until, uid))
    return until


def upsert_user_if_missing(uid):
    _run("INSERT OR IGNORE INTO users(id,name,username,joined) VALUES(?,?,?,?)", (uid, "", "", int(time.time())))


def revoke(uid):
    _run("UPDATE users SET premium_until=0 WHERE id=?", (uid,))


def _today():
    return time.strftime("%Y-%m-%d")


def add_start(uid):
    _run("""INSERT INTO starts(user_id,day,n) VALUES(?,?,1)
            ON CONFLICT(user_id,day) DO UPDATE SET n=n+1""", (uid, _today()))


def starts_today(uid) -> int:
    r = _run("SELECT n FROM starts WHERE user_id=? AND day=?", (uid, _today()), one=True)
    return r["n"] if r else 0


def add_result(uid, title, score, total):
    _run("INSERT INTO results(user_id,title,score,total,ts) VALUES(?,?,?,?,?)",
         (uid, title, score, total, int(time.time())))


def last_results(uid, n=10):
    return _run("SELECT title,score,total,ts FROM results WHERE user_id=? ORDER BY id DESC LIMIT ?",
                (uid, n), many=True)


def stats() -> dict:
    now = int(time.time())
    day0 = now - now % DAY
    return {
        "users": _run("SELECT COUNT(*) c FROM users", one=True)["c"],
        "premium": _run("SELECT COUNT(*) c FROM users WHERE premium_until>?", (now,), one=True)["c"],
        "results": _run("SELECT COUNT(*) c FROM results", one=True)["c"],
        "today": _run("SELECT COUNT(*) c FROM results WHERE ts>=?", (day0,), one=True)["c"],
    }


def premium_list():
    return _run("SELECT id,name,username,premium_until FROM users WHERE premium_until>? ORDER BY premium_until",
                (int(time.time()),), many=True)


def all_ids():
    return [r["id"] for r in _run("SELECT id FROM users", many=True)]
