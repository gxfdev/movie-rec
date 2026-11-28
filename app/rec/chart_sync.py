"""热榜高频同步任务（每 15~30 分钟一次的轻量链路）。

python -m rec.chart_sync --dt 2026-11-28

只做四件事，不跑推荐训练：
1. ads.chart_movie 已经由 ETL 刷新（sync_hot.sh 里先跑 etl.run）
2. 把最新榜单名次写进 MySQL movie_chart
3. 新进榜影片若还没进 movie_snapshot，从 dwd.dim_movie 补一份快照，
   否则 /chart 接口会因为查不到影片把名次丢掉
4. 往 sync_log 记一行完成时间，/stats 的「更新于」读这里，页面就能
   实时显示最近一次同步时间
"""

from __future__ import annotations

import argparse
import logging
import os
import time
from datetime import date, timedelta
from typing import Any

from common import hive, mysql
from common.config import log_dir, today_str
from common.logging import get_logger, set_task
from common.tasks import TaskRun, normalize_dt, task_lock
from rec.features import _normalize_movie
from rec.train import write_charts

logger = get_logger("rec.chart_sync", component="rec")

SYNC_LOG_DDL = """
CREATE TABLE IF NOT EXISTS sync_log (
  id          BIGINT      NOT NULL AUTO_INCREMENT,
  job         VARCHAR(48) NOT NULL,
  dt          DATE        NOT NULL,
  finished_at DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  detail      VARCHAR(255) NOT NULL DEFAULT '',
  PRIMARY KEY (id),
  KEY idx_job_time (job, finished_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

SNAPSHOT_SQL = """
SELECT subject_id, title, original_title, release_year AS year,
       genres, directors, actors, countries, languages,
       duration_min, douban_score AS score, score_count AS rating_count,
       cover_url, detail_url, intro
FROM dwd.dim_movie
WHERE subject_id IN ({placeholders})
"""


def _chunks(items: list[Any], size: int):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def upsert_snapshot_rows(movies: dict[str, dict[str, Any]]) -> int:
    """与 rec.train.upsert_movies 同一份表结构，只是数据来源不同。"""
    rows = []
    for subject_id, movie in movies.items():
        rows.append(
            (
                subject_id,
                movie.get("title") or "",
                movie.get("original_title") or "",
                movie.get("year"),
                "|".join(movie.get("genres") or []),
                "|".join(movie.get("directors") or []),
                "|".join(movie.get("actors") or []),
                "|".join(movie.get("countries") or []),
                "|".join(movie.get("languages") or []),
                movie.get("duration_min"),
                movie.get("rating"),
                int(movie.get("rating_count") or 0),
                movie.get("cover_url") or "",
                movie.get("detail_url") or "",
                movie.get("intro") or "",
            )
        )
    sql = """
        INSERT INTO movie_snapshot
          (subject_id,title,original_title,year,genres,directors,actors,countries,languages,
           duration_min,score,rating_count,cover_url,detail_url,intro)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON DUPLICATE KEY UPDATE
          title=VALUES(title), original_title=VALUES(original_title), year=VALUES(year),
          genres=VALUES(genres), directors=VALUES(directors), actors=VALUES(actors),
          countries=VALUES(countries), languages=VALUES(languages),
          duration_min=VALUES(duration_min), score=VALUES(score),
          rating_count=VALUES(rating_count), cover_url=VALUES(cover_url),
          detail_url=VALUES(detail_url), intro=VALUES(intro)
    """
    total = 0
    for chunk in _chunks(rows, 500):
        total += mysql.execute_many(sql, chunk)
    return total


def refresh_snapshots(dt: str, days: int = 45) -> int:
    """榜单里的影片如果 movie_snapshot 还没有，从 dim_movie 补齐。

    榜单要回看最近若干天，因为一部片可能前几天进过榜、今天名次刷新，
    而 movie_snapshot 只有每日全量任务才写。
    """
    start = (date.fromisoformat(dt) - timedelta(days=days)).isoformat()
    rows = mysql.query(
        "SELECT DISTINCT subject_id FROM movie_chart WHERE dt >= %s AND dt <= %s",
        (start, dt),
    )
    ids = [str(row["subject_id"]) for row in rows if row.get("subject_id")]
    if not ids:
        return 0
    known = {
        str(row["subject_id"])
        for row in mysql.query(
            "SELECT subject_id FROM movie_snapshot WHERE subject_id IN (%s)"
            % ",".join(["%s"] * len(ids)),
            tuple(ids),
        )
    }
    missing = [i for i in ids if i not in known]
    if not missing:
        logger.info("榜单影片快照齐全，无需补快照")
        return 0
    logger.info("榜单中有 %s 部影片缺快照，从 dim_movie 补齐", len(missing))

    # hive.query 是裸 SQL 拼接，这里 ID 全部来自豆瓣（纯数字），仍做一次白名单校验
    safe_ids = [i for i in missing if i and all(c.isalnum() or c in "-_" for c in i)]
    if not safe_ids:
        return 0
    placeholders = ",".join("'" + i + "'" for i in safe_ids)
    hive_rows = hive.query(SNAPSHOT_SQL.format(placeholders=placeholders))
    movies: dict[str, dict[str, Any]] = {}
    for row in hive_rows:
        movie = _normalize_movie(row)
        if movie["subject_id"]:
            movies[movie["subject_id"]] = movie
    if not movies:
        return 0
    # 复用 Dataset 只是为了走同一份 upsert 校验，评分数据这里不涉及
    return upsert_snapshot_rows(movies)


def main() -> None:
    parser = argparse.ArgumentParser(description="MovieRec 热榜高频同步")
    parser.add_argument("--dt", default=os.getenv("DT") or today_str())
    args = parser.parse_args()
    dt = normalize_dt(args.dt)
    set_task("chart_sync")
    started = time.time()
    log_dir("rec")
    logger.info("chart_sync start dt=%s", dt)

    mysql.execute(SYNC_LOG_DDL)

    with task_lock("chart_sync", dt):
        with TaskRun("chart_sync", dt) as task:
            chart_rows = write_charts(dt)
            snapshot_rows = refresh_snapshots(dt)
            detail = f"charts={chart_rows} snapshots={snapshot_rows}"
            mysql.execute(
                "INSERT INTO sync_log (job, dt, detail) VALUES (%s,%s,%s)",
                ("chart_sync", dt, detail),
            )
            task.set_rows(chart_rows + snapshot_rows)
            logger.info(
                "chart_sync done dt=%s charts=%s snapshots=%s cost=%.1fs",
                dt,
                chart_rows,
                snapshot_rows,
                time.time() - started,
            )


if __name__ == "__main__":
    main()
