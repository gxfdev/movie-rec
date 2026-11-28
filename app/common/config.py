"""配置加载：YAML + 环境变量。

容器内默认读取 /app/config.yaml；本地开发时回退到仓库 conf/app/config.yaml。
环境变量优先级高于 YAML，便于 docker compose 注入。
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _default_config_path() -> Path:
    env_path = os.getenv("APP_CONFIG")
    if env_path:
        return Path(env_path)
    container_path = Path("/app/config.yaml")
    if container_path.exists():
        return container_path
    return _REPO_ROOT / "conf" / "app" / "config.yaml"


@lru_cache(maxsize=1)
def load_config() -> dict[str, Any]:
    path = _default_config_path()
    data: dict[str, Any] = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    else:
        data = {}

    # 环境变量覆盖：只覆盖最常用的可调项
    crawler = data.setdefault("crawler", {})
    if os.getenv("CRAWL_QPS"):
        crawler["qps"] = float(os.environ["CRAWL_QPS"])
    if os.getenv("CRAWL_MAX_PAGES"):
        crawler["max_pages_per_run"] = int(os.environ["CRAWL_MAX_PAGES"])
    if os.getenv("CRAWL_RESPECT_ROBOTS"):
        crawler["respect_robots"] = os.environ["CRAWL_RESPECT_ROBOTS"].lower() in {
            "1",
            "true",
            "yes",
        }

    rec = data.setdefault("rec", {})
    for env_key, cfg_key in (
        ("W_CF", "w_cf"),
        ("W_CONTENT", "w_content"),
        ("W_HOT", "w_hot"),
        ("TOPK_NEIGHBOR", "topk_neighbor"),
        ("TOPN_OUTPUT", "topn_output"),
    ):
        if os.getenv(env_key):
            rec[cfg_key] = float(os.environ[env_key]) if "." in os.environ[env_key] else int(
                os.environ[env_key]
            )
    return data


def cfg(path: str, default: Any = None) -> Any:
    """按点分路径读取配置，例如 cfg("rec.w_cf", 0.6)。"""
    node: Any = load_config()
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    return value if value not in (None, "") else default


def env_int(name: str, default: int) -> int:
    try:
        return int(env(name, str(default)) or default)
    except (TypeError, ValueError):
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(env(name, str(default)) or default)
    except (TypeError, ValueError):
        return default


def mysql_settings() -> dict[str, Any]:
    return {
        "host": env("MYSQL_HOST", "127.0.0.1"),
        "port": env_int("MYSQL_PORT", 3306),
        "user": env("MYSQL_USER", "movie"),
        "password": env("MYSQL_PASSWORD", ""),
        "database": env("MYSQL_DB", env("MYSQL_DATABASE", "movie_rec")),
        "charset": "utf8mb4",
    }


def redis_settings() -> dict[str, Any]:
    return {
        "host": env("REDIS_HOST", "127.0.0.1"),
        "port": env_int("REDIS_PORT", 6379),
        "password": env("REDIS_PASSWORD") or None,
        "db": env_int("REDIS_DB", 0),
    }


def hive_settings() -> dict[str, Any]:
    return {
        "host": env("HIVE_HOST", str(cfg("hive.host", "127.0.0.1"))),
        "port": env_int("HIVE_PORT", int(cfg("hive.port", 10000))),
        "auth": env("HIVE_AUTH", str(cfg("hive.auth", "NOSASL"))),
        "database": env("HIVE_DATABASE", str(cfg("hive.database", "default"))),
        "username": env("HIVE_USER", "root"),
    }


def webhdfs_base() -> str:
    return env("WEBHDFS_URL", "http://namenode:9870/webhdfs/v1").rstrip("/")


def log_dir(component: str) -> str:
    base = env("LOG_DIR", f"/logs/{component}")
    Path(base).mkdir(parents=True, exist_ok=True)
    return base


def raw_dir() -> str:
    path = env("RAW_DIR", "/raw")
    Path(path).mkdir(parents=True, exist_ok=True)
    return path


def state_dir() -> str:
    path = env("STATE_DIR", "/state")
    Path(path).mkdir(parents=True, exist_ok=True)
    return path


def failed_dir() -> str:
    path = env("FAILED_DIR", "/failed")
    Path(path).mkdir(parents=True, exist_ok=True)
    return path


def sql_dir() -> str:
    return env("SQL_DIR", "/sql") or "/sql"


def app_env() -> str:
    return env("APP_ENV", "dev") or "dev"


def today_str() -> str:
    from datetime import date

    return env("DT", date.today().isoformat()) or date.today().isoformat()
