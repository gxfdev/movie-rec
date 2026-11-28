"""数据更新定时调度（常驻容器）。

按 `.env` 的 `DATA_SOURCE` 决定每天跑什么（默认 douban，**不需要任何 API Key**）：
  douban / movielens / tmdb / both -> python -m datasource.sync --source <值>
  crawler                          -> python -m crawler.run --mode incremental（桌面版 HTML 爬虫，可选）

时间由 CRAWL_CRON_HOUR / CRAWL_CRON_MINUTE 控制，默认每天 03:30。
立即执行一次：CRAWL_RUN_NOW=1（或 docker compose restart crawler 前设置）。
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

from apscheduler.schedulers.background import BackgroundScheduler

from common.config import env, env_int, log_dir
from common.logging import get_logger, set_task

logger = get_logger("crawler.scheduler", component="crawler")

DEFAULT_SOURCE = "douban"


def _command(dt: str) -> list[str]:
    source = (env("DATA_SOURCE", DEFAULT_SOURCE) or DEFAULT_SOURCE).strip().lower()
    if source == "crawler":
        return [sys.executable, "-m", "crawler.run", "--mode", "incremental", "--dt", dt]
    return [sys.executable, "-m", "datasource.sync", "--source", source, "--dt", dt]


def run_once() -> None:
    dt = os.getenv("DT") or time.strftime("%Y-%m-%d")
    cmd = _command(dt)
    logger.info("scheduled sync start dt=%s cmd=%s", dt, " ".join(cmd[1:]))
    env_vars = os.environ.copy()
    env_vars.setdefault("DT", dt)
    try:
        result = subprocess.run(cmd, env=env_vars, check=False)
        logger.info("scheduled sync finished dt=%s exit=%s", dt, result.returncode)
    except Exception as exc:  # noqa: BLE001
        logger.exception("scheduled sync error: %s", exc)


def main() -> None:
    set_task("crawler-scheduler")
    log_dir("crawler")
    hour = env_int("CRAWL_CRON_HOUR", 3)
    minute = env_int("CRAWL_CRON_MINUTE", 30)

    scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    scheduler.add_job(run_once, "cron", hour=hour, minute=minute, id="daily_sync", max_instances=1)
    scheduler.start()
    logger.info("data scheduler started at %02d:%02d, source=%s", hour, minute,
                env("DATA_SOURCE", DEFAULT_SOURCE))

    if os.getenv("CRAWL_RUN_NOW", "").lower() in {"1", "true", "yes"}:
        run_once()

    stop = False

    def handler(signum, frame) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)
    while not stop:
        time.sleep(5)
    scheduler.shutdown(wait=False)
    logger.info("data scheduler stopped")


if __name__ == "__main__":
    main()
