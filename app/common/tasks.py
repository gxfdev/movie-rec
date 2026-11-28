"""任务台账与分布式锁。"""

from __future__ import annotations

import logging
import secrets
from contextlib import contextmanager
from datetime import date, datetime
from typing import Iterator

from common import mysql
from common.redis_client import get_redis

logger = logging.getLogger(__name__)


class TaskLocked(RuntimeError):
    pass


def normalize_dt(value: str | date | datetime | None) -> str:
    if value is None:
        return date.today().isoformat()
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10]


class TaskRun:
    """把一次离线任务写入 task_run 表；MySQL 不可用时降级为仅日志。"""

    def __init__(self, task_name: str, dt: str | date | None = None) -> None:
        self.task_name = task_name
        self.dt = normalize_dt(dt)
        self.task_id: int | None = None
        self.rows_affect = 0
        self.status = "RUNNING"

    def __enter__(self) -> "TaskRun":
        try:
            self.task_id = mysql.insert(
                """
                INSERT INTO task_run (task_name, dt, status, started_at)
                VALUES (%s, %s, 'RUNNING', NOW())
                """,
                (self.task_name, self.dt),
            )
        except Exception as exc:
            logger.warning("task_run unavailable (%s); continue without ledger", exc)
            self.task_id = None
        return self

    def set_rows(self, rows: int) -> None:
        self.rows_affect = int(rows)

    def __exit__(self, exc_type, exc, tb) -> bool:
        status = "FAILED" if exc_type else "SUCCESS"
        err_msg = None
        if exc is not None:
            err_msg = (f"{exc_type.__name__}: {exc}")[:500] if exc_type else str(exc)[:500]
        self.status = status
        if self.task_id is not None:
            try:
                mysql.execute(
                    """
                    UPDATE task_run
                    SET status=%s, rows_affect=%s, finished_at=NOW(), err_msg=%s
                    WHERE id=%s
                    """,
                    (status, self.rows_affect, err_msg, self.task_id),
                )
            except Exception as update_exc:
                logger.warning("failed to update task_run %s: %s", self.task_id, update_exc)
        return False


@contextmanager
def task_lock(name: str, dt: str, ttl: int = 7200) -> Iterator[None]:
    """Redis 分布式锁；Redis 不可用时退化为无锁（单机任务仍可执行）。"""
    key = f"lock:task:{name}:{normalize_dt(dt)}"
    token = secrets.token_hex(8)
    client = None
    acquired = False
    try:
        client = get_redis()
        acquired = bool(client.set(key, token, nx=True, ex=ttl))
    except Exception as exc:
        logger.warning("redis lock unavailable (%s); running without lock", exc)
        client = None
        acquired = True
    if not acquired:
        raise TaskLocked(f"task {name} for {dt} is already running")

    try:
        yield
    finally:
        if client is not None and acquired:
            try:
                client.eval(
                    "if redis.call('get', KEYS[1]) == ARGV[1] then "
                    "return redis.call('del', KEYS[1]) else return 0 end",
                    1,
                    key,
                    token,
                )
            except Exception:
                pass
