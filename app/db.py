"""SQLite 持久层。

labs: 按实验室保存配对摘要,同一实验室换报为整份替换(upsert),
      每次成功换报 version 自增,用于签发前的"数据是否已变"核对。
sheets: 核查单,保存签发当时的实验室快照与换算参数,旧单可按单号原样复算。
"""
import sqlite3

from flask import current_app, g

_SCHEMA = """
CREATE TABLE IF NOT EXISTS labs (
    lab_code   TEXT PRIMARY KEY,
    n          INTEGER NOT NULL,
    sum_x      REAL NOT NULL,
    sum_y      REAL NOT NULL,
    sum_xx     REAL NOT NULL,
    sum_yy     REAL NOT NULL,
    sum_xy     REAL NOT NULL,
    version    INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sheets (
    sheet_id   TEXT PRIMARY KEY,
    status     TEXT NOT NULL,              -- draft / issued
    params     TEXT NOT NULL,              -- JSON: 新旧量具线性换算参数
    labs       TEXT NOT NULL,              -- JSON: 签发时实验室快照
    result     TEXT NOT NULL,              -- JSON: 计算结果
    created_at TEXT NOT NULL,
    issued_at  TEXT
);
"""


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        conn = sqlite3.connect(
            current_app.config["DB_PATH"],
            detect_types=sqlite3.PARSE_DECLTYPES,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


def close_db(exc=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db() -> None:
    get_db().executescript(_SCHEMA)
    get_db().commit()
