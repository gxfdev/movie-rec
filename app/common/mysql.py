"""MySQL 访问封装（PyMySQL，参数化查询）。"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterable, Iterator, Sequence

import pymysql
from pymysql.cursors import DictCursor

from common.config import mysql_settings


def get_connection() -> pymysql.connections.Connection:
    settings = mysql_settings()
    return pymysql.connect(
        host=settings["host"],
        port=settings["port"],
        user=settings["user"],
        password=settings["password"],
        database=settings["database"],
        charset=settings["charset"],
        cursorclass=DictCursor,
        autocommit=False,
        connect_timeout=5,
        read_timeout=30,
        write_timeout=30,
    )


@contextmanager
def connection() -> Iterator[pymysql.connections.Connection]:
    conn = get_connection()
    try:
        yield conn
    finally:
        conn.close()


def ping() -> bool:
    try:
        with connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 AS ok")
                return cur.fetchone() is not None
    except Exception:
        return False


def query(sql: str, params: Sequence[Any] | dict[str, Any] | None = None) -> list[dict[str, Any]]:
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return list(cur.fetchall())


def query_one(
    sql: str, params: Sequence[Any] | dict[str, Any] | None = None
) -> dict[str, Any] | None:
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql: str, params: Sequence[Any] | dict[str, Any] | None = None) -> int:
    with connection() as conn:
        try:
            with conn.cursor() as cur:
                affected = cur.execute(sql, params)
            conn.commit()
            return affected
        except Exception:
            conn.rollback()
            raise


def insert(sql: str, params: Sequence[Any] | dict[str, Any] | None = None) -> int:
    """执行 INSERT 并返回自增主键。"""
    with connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                last_id = cur.lastrowid
            conn.commit()
            return int(last_id or 0)
        except Exception:
            conn.rollback()
            raise


def execute_many(sql: str, rows: Iterable[Sequence[Any]]) -> int:
    with connection() as conn:
        try:
            with conn.cursor() as cur:
                affected = cur.executemany(sql, list(rows))
            conn.commit()
            return affected
        except Exception:
            conn.rollback()
            raise


def execute_script(sql_text: str) -> None:
    """执行多条以分号分隔的 MySQL 语句（用于初始化/运维）。"""
    from common.hive import split_sql

    with connection() as conn:
        try:
            with conn.cursor() as cur:
                for statement in split_sql(sql_text):
                    if statement.strip():
                        cur.execute(statement)
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def table_exists(table: str) -> bool:
    row = query_one(
        """
        SELECT COUNT(*) AS cnt
        FROM information_schema.tables
        WHERE table_schema = DATABASE() AND table_name = %s
        """,
        (table,),
    )
    return bool(row and row["cnt"])
