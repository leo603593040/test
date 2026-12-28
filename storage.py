import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

DATABASE = Path(os.getenv("CHATROOM_DB", Path(__file__).with_name("chatroom.db")))


@contextmanager
def connection():
    db = sqlite3.connect(DATABASE)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def initialize():
    with connection() as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
                display_name TEXT NOT NULL, last_seen REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS rooms (
                id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL
            );
            INSERT OR IGNORE INTO rooms VALUES (1, '大厅');
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY, room_id INTEGER NOT NULL REFERENCES rooms,
                user TEXT NOT NULL REFERENCES users(username), content TEXT NOT NULL,
                type TEXT NOT NULL, timestamp REAL UNIQUE NOT NULL
            );
            CREATE INDEX IF NOT EXISTS room_history ON messages(room_id, timestamp);
        """)


def touch(db, user, display_name=None):
    db.execute("""
        INSERT INTO users(username, display_name, last_seen) VALUES (?, ?, ?)
        ON CONFLICT(username) DO UPDATE SET
            display_name=COALESCE(?, users.display_name), last_seen=excluded.last_seen
    """, (user, display_name or user, time.time(), display_name))


def register(user, display_name=None):
    with connection() as db:
        touch(db, user, display_name)
        return dict(db.execute("SELECT * FROM users WHERE username=?", (user,)).fetchone())


def users():
    with connection() as db:
        return [dict(row) for row in db.execute("SELECT * FROM users ORDER BY id")]


def rooms():
    with connection() as db:
        return [dict(row) for row in db.execute("SELECT * FROM rooms ORDER BY id")]


def create_room(name):
    with connection() as db:
        row = db.execute("INSERT OR IGNORE INTO rooms(name) VALUES (?)", (name,))
        if row.rowcount:
            return {"id": row.lastrowid, "name": name}


def room_exists(room_id):
    with connection() as db:
        return bool(db.execute("SELECT 1 FROM rooms WHERE id=?", (room_id,)).fetchone())


def save(user, content, type, room_id):
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM rooms WHERE id=?", (room_id,)).fetchone():
            return None
        touch(db, user)
        # Keep the exclusive feed cursor increasing across bursts and clock rollback.
        previous = db.execute("SELECT MAX(timestamp) FROM messages").fetchone()[0]
        stamp = max(time.time(), (previous or 0) + 0.000001)
        row = db.execute("""
            INSERT INTO messages(room_id, user, content, type, timestamp)
            VALUES (?, ?, ?, ?, ?)
        """, (room_id, user, content, type, stamp))
        return dict(db.execute("SELECT * FROM messages WHERE id=?", (row.lastrowid,)).fetchone())


def feed(since, room_id, limit):
    with connection() as db:
        if room_id is None:
            rows = db.execute("SELECT * FROM messages WHERE timestamp>? ORDER BY timestamp LIMIT ?",
                              (since, limit))
        else:
            rows = db.execute("""
                SELECT * FROM messages WHERE room_id=? AND timestamp>?
                ORDER BY timestamp LIMIT ?
            """, (room_id, since, limit))
        return [dict(row) for row in rows]


def counts():
    with connection() as db:
        return dict(db.execute("""
            SELECT (SELECT COUNT(*) FROM users) AS members,
                   (SELECT COUNT(*) FROM messages) AS messages
        """).fetchone())
