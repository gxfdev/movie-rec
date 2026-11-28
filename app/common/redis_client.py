"""Redis 访问封装。"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

import redis

from common.config import redis_settings


@lru_cache(maxsize=1)
def get_redis() -> redis.Redis:
    settings = redis_settings()
    return redis.Redis(
        host=settings["host"],
        port=settings["port"],
        password=settings["password"],
        db=settings["db"],
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
    )


def ping() -> bool:
    try:
        return bool(get_redis().ping())
    except Exception:
        return False


def set_json(key: str, value: Any, ttl: int | None = None) -> bool:
    try:
        payload = json.dumps(value, ensure_ascii=False, default=str)
        return bool(get_redis().set(key, payload, ex=ttl))
    except Exception:
        return False


def get_json(key: str) -> Any | None:
    try:
        raw = get_redis().get(key)
        return json.loads(raw) if raw else None
    except Exception:
        return None


def delete(*keys: str) -> int:
    try:
        return int(get_redis().delete(*keys))
    except Exception:
        return 0


def expire(key: str, ttl: int) -> bool:
    try:
        return bool(get_redis().expire(key, ttl))
    except Exception:
        return False


def incr_with_ttl(key: str, ttl: int) -> int | None:
    try:
        client = get_redis()
        value = int(client.incr(key))
        if value == 1:
            client.expire(key, ttl)
        return value
    except Exception:
        return None
