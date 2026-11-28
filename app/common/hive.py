"""HiveServer2 访问封装（PyHive + NOSASL）。"""

from __future__ import annotations

import logging
import socket
from contextlib import closing
from typing import Any, Iterator

import pandas as pd
from pyhive import hive

from common.config import hive_settings

logger = logging.getLogger(__name__)


def get_connection(database: str | None = None) -> hive.Connection:
    settings = hive_settings()
    auth = str(settings["auth"]).upper()
    if auth == "NONE":
        auth = "NOSASL"
    return hive.Connection(
        host=settings["host"],
        port=settings["port"],
        username=settings["username"],
        database=database or settings["database"],
        auth=auth,
    )


def is_available(timeout: float = 2.0) -> bool:
    settings = hive_settings()
    try:
        with socket.create_connection((settings["host"], settings["port"]), timeout=timeout):
            pass
    except OSError:
        return False
    try:
        with closing(get_connection()) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchall()
        return True
    except Exception:
        return False


def query(sql: str, database: str | None = None) -> list[dict[str, Any]]:
    with closing(get_connection(database)) as conn:
        with conn.cursor() as cur:
            cur.execute(sql)
            columns = [desc[0].split(".")[-1] for desc in (cur.description or [])]
            rows = cur.fetchall()
    return [dict(zip(columns, row)) for row in rows]


def query_df(sql: str, database: str | None = None) -> pd.DataFrame:
    with closing(get_connection(database)) as conn:
        with conn.cursor() as cur:
            cur.execute(sql)
            columns = [desc[0].split(".")[-1] for desc in (cur.description or [])]
            rows = cur.fetchall()
    return pd.DataFrame(rows, columns=columns)


def execute(sql: str, database: str | None = None) -> None:
    with closing(get_connection(database)) as conn:
        with conn.cursor() as cur:
            cur.execute(sql)


def execute_script(
    sql_text: str,
    hivevars: dict[str, str] | None = None,
    database: str | None = None,
    log_each: bool = True,
) -> int:
    """逐条执行 Hive SQL 脚本，返回成功执行的语句数。

    Hive 2.3 的 JDBC/PyHive 不支持一次 execute 多条语句，因此这里做安全的
    引号/注释感知拆分；${dt} 与 ${hivevar:dt} 在客户端替换。
    """
    variables = hivevars or {}
    statements = split_sql(substitute_vars(sql_text, variables))
    count = 0
    with closing(get_connection(database)) as conn:
        with conn.cursor() as cur:
            for idx, statement in enumerate(statements, start=1):
                # Hive 2.3 的 ParseDriver 不接受以 `--` 行注释开头的语句
                # （executeStatement 场景），这里把整行注释剔除掉。
                statement = _strip_leading_comments(statement)
                if not statement.strip():
                    continue
                if log_each:
                    preview = " ".join(statement.split())[:160]
                    logger.info("hive statement %s/%s: %s", idx, len(statements), preview)
                cur.execute(statement)
                # DDL / INSERT 无结果集；部分 Hive 版本要求消费结果
                try:
                    if cur.description:
                        cur.fetchall()
                except Exception:
                    pass
                count += 1
    return count


def _strip_leading_comments(statement: str) -> str:
    """去掉语句前部的整行 `--` 注释与空行，保留语句主体。"""
    lines = statement.splitlines()
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if not stripped or stripped.startswith("--"):
            i += 1
            continue
        break
    return "\n".join(lines[i:])


def substitute_vars(sql_text: str, variables: dict[str, str]) -> str:
    result = sql_text
    for key, value in variables.items():
        result = result.replace("${hivevar:" + key + "}", str(value))
        result = result.replace("${" + key + "}", str(value))
    return result


def split_sql(sql_text: str) -> list[str]:
    """按分号拆分 SQL，忽略字符串、反引号、-- 行注释与 /* */ 块注释中的分号。"""
    statements: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(sql_text)
    single = False
    double = False
    backtick = False
    line_comment = False
    block_comment = False

    while i < n:
        ch = sql_text[i]
        nxt = sql_text[i + 1] if i + 1 < n else ""

        if line_comment:
            buf.append(ch)
            if ch == "\n":
                line_comment = False
            i += 1
            continue
        if block_comment:
            buf.append(ch)
            if ch == "*" and nxt == "/":
                buf.append(nxt)
                i += 2
                block_comment = False
            else:
                i += 1
            continue
        if single:
            buf.append(ch)
            if ch == "\\" and nxt:
                buf.append(nxt)
                i += 2
                continue
            if ch == "'":
                if nxt == "'":
                    buf.append(nxt)
                    i += 2
                    continue
                single = False
            i += 1
            continue
        if double:
            buf.append(ch)
            if ch == "\\" and nxt:
                buf.append(nxt)
                i += 2
                continue
            if ch == '"':
                double = False
            i += 1
            continue
        if backtick:
            buf.append(ch)
            if ch == "`":
                backtick = False
            i += 1
            continue

        if ch == "-" and nxt == "-":
            buf.append(ch)
            buf.append(nxt)
            i += 2
            line_comment = True
            continue
        if ch == "/" and nxt == "*":
            buf.append(ch)
            buf.append(nxt)
            i += 2
            block_comment = True
            continue
        if ch == "'":
            single = True
            buf.append(ch)
            i += 1
            continue
        if ch == '"':
            double = True
            buf.append(ch)
            i += 1
            continue
        if ch == "`":
            backtick = True
            buf.append(ch)
            i += 1
            continue
        if ch == ";":
            statement = "".join(buf).strip()
            if statement:
                statements.append(statement)
            buf = []
            i += 1
            continue

        buf.append(ch)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def iter_batches(items: list[Any], size: int) -> Iterator[list[Any]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]

