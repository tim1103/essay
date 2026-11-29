"""SQLite 访问层：WAL、busy_timeout、显式事务。"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from flask import current_app, g

# 统计写入串行化（§10：100 并发心跳不丢）
STATS_LOCK = threading.Lock()


def connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect(current_app.config["DB_PATH"])
    return g.db


def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@contextmanager
def tx(conn: sqlite3.Connection | None = None):
    """显式事务：BEGIN IMMEDIATE，异常回滚。"""
    db = conn or get_db()
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except Exception:
        db.execute("ROLLBACK")
        raise
    else:
        db.execute("COMMIT")


def query(sql: str, args: tuple | list = (), conn: sqlite3.Connection | None = None) -> list[sqlite3.Row]:
    return (conn or get_db()).execute(sql, args).fetchall()


def query_one(sql: str, args: tuple | list = (), conn: sqlite3.Connection | None = None):
    return (conn or get_db()).execute(sql, args).fetchone()


def scalar(sql: str, args: tuple | list = (), conn: sqlite3.Connection | None = None, default=None):
    row = query_one(sql, args, conn)
    if row is None:
        return default
    return row[0]


def execute(sql: str, args: tuple | list = (), conn: sqlite3.Connection | None = None) -> sqlite3.Cursor:
    return (conn or get_db()).execute(sql, args)


# ---------------- 初始化 ----------------

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")


def init_schema(db_path: str, admin_password_hash: str) -> None:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = connect(db_path)
    try:
        with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
            conn.executescript(f.read())
        # 单教师账号 admin / 123456（首次登录强制改密）
        cur = conn.execute("SELECT id FROM teacher WHERE id=1")
        if cur.fetchone() is None:
            conn.execute(
                "INSERT INTO teacher (id, username, password_hash, must_change_pw, session_epoch)"
                " VALUES (1, 'admin', ?, 1, 0)",
                (admin_password_hash,),
            )
        cur = conn.execute("SELECT id FROM announcement WHERE id=1")
        if cur.fetchone() is None:
            conn.execute(
                "INSERT INTO announcement (id, content, enabled, updated_at) VALUES (1, '', 1, datetime('now','localtime'))"
            )
    finally:
        conn.close()


# 轻量迁移：老库缺列时自动补齐（不破坏数据）
EXPECTED_COLUMNS = {
    "files": {
        "purged": "INTEGER NOT NULL DEFAULT 0",
        "folder_snapshot": "TEXT",
        "orig_name_snapshot": "TEXT",
        "batch_id": "TEXT",
    },
}


def ensure_columns(db_path: str) -> list[str]:
    """检查并补齐新增列，返回实际补齐的列表（幂等）。"""
    added: list[str] = []
    conn = connect(db_path)
    try:
        for table, cols in EXPECTED_COLUMNS.items():
            have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            if not have:
                continue
            for col, ddl in cols.items():
                if col not in have:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
                    added.append(f"{table}.{col}")
    finally:
        conn.close()
    return added


def init_app(app):
    app.teardown_appcontext(close_db)
