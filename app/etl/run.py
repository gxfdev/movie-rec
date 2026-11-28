"""ODS -> DWD/DWS 清洗任务。

python -m etl.run --dt 2026-11-28
"""

from __future__ import annotations

import argparse
import logging
import os
import time
from pathlib import Path

from common import hive
from common.config import log_dir, sql_dir, today_str
from common.logging import get_logger, set_task
from common.tasks import TaskRun, normalize_dt, task_lock
from common.webhdfs import WebHDFS

logger = get_logger("etl.run", component="etl")

ODS_TABLES = (
    ("ods.ods_movie", "/warehouse/ods/movie"),
    ("ods.ods_movie_credit", "/warehouse/ods/movie_credit"),
    ("ods.ods_user_rating", "/warehouse/ods/user_rating"),
    ("ods.ods_crawl_log", "/warehouse/ods/crawl_log"),
    ("ods.ods_movie_chart", "/warehouse/ods/chart"),
)

STAGING_TABLES = (
    ("ods.stg_rec_result", "/warehouse/staging/rec_result"),
    ("ods.stg_rec_similar", "/warehouse/staging/rec_similar"),
    ("ods.stg_eval_report", "/warehouse/staging/eval_report"),
)


def _read_sql(name: str) -> str:
    path = Path(sql_dir()) / name
    if not path.exists():
        path = Path(__file__).resolve().parents[2] / "sql" / name
    return path.read_text(encoding="utf-8")


def add_partitions(dt: str) -> int:
    try:
        webhdfs = WebHDFS()
    except Exception:
        webhdfs = None

    added = 0
    for table, base in ODS_TABLES + STAGING_TABLES:
        location = f"{base}/dt={dt}"
        exists = True
        if webhdfs is not None:
            try:
                exists = webhdfs.exists(location)
            except Exception:
                exists = True
        if not exists:
            logger.info("skip missing partition %s", location)
            continue
        try:
            hive.execute(
                f"ALTER TABLE {table} ADD IF NOT EXISTS PARTITION (dt='{dt}') "
                f"LOCATION '{location}'"
            )
            added += 1
        except Exception as exc:
            logger.warning("add partition failed table=%s dt=%s: %s", table, dt, exc)
    return added


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MovieRec Hive ETL")
    parser.add_argument("--dt", default=os.getenv("DT") or today_str())
    parser.add_argument("--skip-partitions", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    dt = normalize_dt(args.dt)
    set_task("etl")
    started = time.time()
    log_dir("etl")
    logger.info("etl start dt=%s", dt)

    if not hive.is_available(timeout=2.0):
        raise RuntimeError("HiveServer2 不可用，请检查 hive-server 容器")

    with task_lock("etl", dt):
        with TaskRun("etl", dt) as task:
            if not args.skip_partitions:
                count = add_partitions(dt)
                logger.info("partitions added=%s", count)
            statements = hive.execute_script(_read_sql("02_etl.hql"), hivevars={"dt": dt})
            rows = hive.query("SELECT COUNT(*) AS cnt FROM dwd.dim_movie")
            total = int(rows[0]["cnt"]) if rows else 0
            task.set_rows(total)
            logger.info(
                "etl done dt=%s statements=%s dim_movie_rows=%s cost=%.1fs",
                dt,
                statements,
                total,
                time.time() - started,
            )


if __name__ == "__main__":
    main()
