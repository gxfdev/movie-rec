"""离线推荐主流程。

python -m rec.train --dt 2026-11-28
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import tempfile
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from common import hive, mysql
from common.config import cfg, log_dir, sql_dir, today_str
from common.logging import get_logger, set_task
from common.redis_client import get_redis
from common.tasks import TaskRun, normalize_dt, task_lock
from common.webhdfs import WebHDFS, WebHDFSError
from rec.features import (
    Dataset,
    build_content_tokens,
    build_matrix,
    hot_scores,
    load_dataset,
)
from rec.model import (
    ContentModel,
    ItemCFModel,
    RecParams,
    evaluate,
    recommend_all,
    similar_items,
)

logger = get_logger("rec.train", component="rec")

ALGO_VERSION = str(cfg("rec.algo_version", "hybrid-v1.2"))


def _chunks(items: list[Any], size: int):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def upsert_movies(dataset: Dataset) -> int:
    rows = []
    for subject_id, movie in dataset.movies.items():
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


def write_recs(recs: list[tuple[str, str, float, int, str]], dt: str) -> int:
    mysql.execute("DELETE FROM rec_result WHERE dt=%s", (dt,))
    rows = [(user, subject, score, rank, reason, ALGO_VERSION, dt) for user, subject, score, rank, reason in recs]
    sql = """
        INSERT INTO rec_result (user_id, subject_id, score, rank_no, reason, algo_ver, dt)
        VALUES (%s,%s,%s,%s,%s,%s,%s)
    """
    total = 0
    for chunk in _chunks(rows, 1000):
        total += mysql.execute_many(sql, chunk)
    return total


def write_similar(similar: list[tuple[str, str, float, int, str]], dt: str) -> int:
    mysql.execute("DELETE FROM rec_similar WHERE dt=%s", (dt,))
    rows = [(source, target, similarity, rank, algo, dt) for source, target, similarity, rank, algo in similar]
    sql = """
        INSERT INTO rec_similar (subject_id, sim_subject_id, similarity, rank_no, algo, dt)
        VALUES (%s,%s,%s,%s,%s,%s)
    """
    total = 0
    for chunk in _chunks(rows, 1000):
        total += mysql.execute_many(sql, chunk)
    return total


REVIEW_DDL = """
CREATE TABLE IF NOT EXISTS movie_review (
  id           BIGINT       NOT NULL AUTO_INCREMENT,
  subject_id   VARCHAR(32)  NOT NULL,
  excerpt      VARCHAR(200) NOT NULL,
  useful_count INT          DEFAULT 0,
  comment_time VARCHAR(32)  DEFAULT NULL,
  PRIMARY KEY (id),
  KEY idx_subject (subject_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

REVIEW_SQL = """
SELECT subject_id, comment_digest, useful_count, comment_time FROM (
  SELECT subject_id, comment_digest, useful_count, comment_time,
         ROW_NUMBER() OVER (PARTITION BY subject_id ORDER BY useful_count DESC) AS rn
  FROM dwd.fact_user_rating
  WHERE comment_digest IS NOT NULL AND length(comment_digest) > 8
) t WHERE rn <= 6
"""


def write_reviews() -> int:
    """把 DWD 层的真实短评摘要搬到 MySQL，供详情页展示。失败不影响主流程。"""
    try:
        rows = hive.query(REVIEW_SQL)
    except Exception as exc:  # noqa: BLE001
        logger.warning("短评同步跳过：%s", exc)
        return 0
    if not rows:
        return 0
    payload = [
        (
            str(row.get("subject_id") or ""),
            str(row.get("comment_digest") or "")[:200],
            int(row.get("useful_count") or 0),
            str(row.get("comment_time") or ""),
        )
        for row in rows
        if row.get("subject_id") and row.get("comment_digest")
    ]
    mysql.execute(REVIEW_DDL)
    mysql.execute("TRUNCATE TABLE movie_review")
    sql = "INSERT INTO movie_review (subject_id, excerpt, useful_count, comment_time) VALUES (%s,%s,%s,%s)"
    total = 0
    for chunk in _chunks(payload, 500):
        total += mysql.execute_many(sql, chunk)
    return total


CHART_DDL = """
CREATE TABLE IF NOT EXISTS movie_chart (
  chart_key  VARCHAR(48) NOT NULL,
  chart_name VARCHAR(64) NOT NULL DEFAULT '',
  rank_no    INT         NOT NULL DEFAULT 0,
  subject_id VARCHAR(32) NOT NULL,
  dt         DATE        NOT NULL,
  created_at DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (chart_key, subject_id),
  KEY idx_key_rank (chart_key, rank_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

CHART_SQL = """
SELECT chart_key, chart_name, rank_no, subject_id FROM (
  SELECT chart_key, chart_name, rank_no, subject_id,
         ROW_NUMBER() OVER (PARTITION BY chart_key, subject_id ORDER BY crawl_time DESC) AS rn
  FROM ads.chart_movie
  WHERE dt >= '{start}' AND dt <= '{dt}'
) t WHERE rn = 1
"""


def write_charts(dt: str, days: int = 45) -> int:
    """把豆瓣榜单名次搬到 MySQL，首页「实时热榜」直接按名次渲染。

    榜单是每日增量采集的，单看某一天的分区只有当天新进榜的片子，
    所以要回看最近若干天、按 (榜单, 影片) 取最后一次采集的名次。
    """
    start = (date.fromisoformat(dt) - timedelta(days=days)).isoformat()
    try:
        rows = hive.query(CHART_SQL.format(start=start, dt=dt))
    except Exception as exc:  # noqa: BLE001
        logger.warning("榜单同步跳过：%s", exc)
        return 0
    if not rows:
        return 0

    payload = []
    for row in rows:
        subject_id = str(row.get("subject_id") or "").strip()
        if not subject_id:
            continue
        payload.append(
            (
                str(row.get("chart_key") or "")[:48],
                str(row.get("chart_name") or "")[:64],
                int(row.get("rank_no") or 0),
                subject_id,
                dt,
            )
        )
    mysql.execute(CHART_DDL)
    mysql.execute("DELETE FROM movie_chart")
    sql = (
        "INSERT INTO movie_chart (chart_key, chart_name, rank_no, subject_id, dt) "
        "VALUES (%s,%s,%s,%s,%s)"
    )
    total = 0
    for chunk in _chunks(payload, 500):
        total += mysql.execute_many(sql, chunk)
    return total


def write_eval(metrics: dict[str, float], dt: str) -> None:
    baseline = metrics.get("baseline_HitRate@10", 0.0)
    for metric, value in metrics.items():
        if metric.startswith("baseline_"):
            continue
        base = baseline if metric == "HitRate@10" else 0.0
        mysql.execute(
            """
            INSERT INTO eval_report (dt, algo_ver, metric, metric_value, baseline_value, delta)
            VALUES (%s,%s,%s,%s,%s,%s)
            ON DUPLICATE KEY UPDATE
              metric_value=VALUES(metric_value), baseline_value=VALUES(baseline_value),
              delta=VALUES(delta), created_at=NOW()
            """,
            (dt, ALGO_VERSION, metric, float(value), float(base), float(value) - float(base)),
        )


def _item_payload(
    movie: dict[str, Any],
    rank: int,
    score: float,
    reason: str,
    similarity: float | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "rank": rank,
        "subject_id": movie["subject_id"],
        "title": movie.get("title") or "未知影片",
        "year": movie.get("year"),
        "score": round(float(score), 4),
        "reason": reason,
        "genres": movie.get("genres") or [],
        "rating": movie.get("rating"),
        "rating_count": movie.get("rating_count"),
        "cover_url": movie.get("cover_url") or "",
    }
    if similarity is not None:
        payload["similarity"] = round(float(similarity), 4)
    return payload


def write_redis(
    dataset: Dataset,
    recs: list[tuple[str, str, float, int, str]],
    similar: list[tuple[str, str, float, int, str]],
    hot: np.ndarray,
    item_ids: list[str],
) -> int:
    try:
        client = get_redis()
        client.ping()
    except Exception as exc:
        logger.warning("redis unavailable, skip cache warmup: %s", exc)
        return 0

    generated_at = datetime.now().isoformat(timespec="seconds")
    ttl_user = int(cfg("api.cache_ttl_user", 21600))
    ttl_similar = int(cfg("api.cache_ttl_similar", 86400))
    ttl_hot = int(cfg("api.cache_ttl_hot", 3600))

    # 影片详情 hash
    pipe = client.pipeline(transaction=False)
    commands = 0
    for subject_id, movie in dataset.movies.items():
        pipe.hset(
            f"movie:{subject_id}",
            mapping={
                "subject_id": subject_id,
                "title": movie.get("title") or "",
                "original_title": movie.get("original_title") or "",
                "year": str(movie.get("year") or ""),
                "genres": "|".join(movie.get("genres") or []),
                "directors": "|".join(movie.get("directors") or []),
                "actors": "|".join(movie.get("actors") or []),
                "countries": "|".join(movie.get("countries") or []),
                "languages": "|".join(movie.get("languages") or []),
                "duration_min": str(movie.get("duration_min") or ""),
                "rating": str(movie.get("rating") or ""),
                "rating_count": str(movie.get("rating_count") or 0),
                "cover_url": movie.get("cover_url") or "",
                "detail_url": movie.get("detail_url") or "",
                "intro": (movie.get("intro") or "")[:2000],
            },
        )
        pipe.expire(f"movie:{subject_id}", ttl_similar)
        commands += 2
        if commands >= 1000:
            pipe.execute()
            pipe = client.pipeline(transaction=False)
            commands = 0
    if commands:
        pipe.execute()

    # 热度榜
    hot_order = np.argsort(-hot)[:200]
    hot_items = []
    for rank, idx in enumerate(hot_order, start=1):
        movie = dataset.movies[item_ids[int(idx)]]
        hot_items.append(_item_payload(movie, rank, float(hot[idx]), "hot"))
    client.set(
        "rec:hot:global",
        json.dumps(
            {"algo_version": ALGO_VERSION, "generated_at": generated_at, "items": hot_items},
            ensure_ascii=False,
        ),
        ex=ttl_hot,
    )

    # 用户推荐
    grouped: dict[str, list[tuple[str, float, int, str]]] = defaultdict(list)
    for user, subject, score, rank, reason in recs:
        grouped[user].append((subject, score, rank, reason))
    pipe = client.pipeline(transaction=False)
    commands = 0
    for user, items in grouped.items():
        payload_items = []
        for subject, score, rank, reason in sorted(items, key=lambda x: x[2]):
            movie = dataset.movies.get(subject)
            if not movie:
                continue
            payload_items.append(_item_payload(movie, rank, score, reason))
        payload = {
            "algo_version": ALGO_VERSION,
            "generated_at": generated_at,
            "items": payload_items,
        }
        pipe.set(f"rec:u:{user}", json.dumps(payload, ensure_ascii=False), ex=ttl_user)
        commands += 1
        if commands >= 500:
            pipe.execute()
            pipe = client.pipeline(transaction=False)
            commands = 0
    if commands:
        pipe.execute()

    # 相似影片
    grouped_sim: dict[str, list[tuple[str, float, int, str]]] = defaultdict(list)
    for source, target, similarity, rank, algo in similar:
        grouped_sim[source].append((target, similarity, rank, algo))
    pipe = client.pipeline(transaction=False)
    commands = 0
    for source, items in grouped_sim.items():
        payload_items = []
        for target, similarity, rank, algo in sorted(items, key=lambda x: x[2]):
            movie = dataset.movies.get(target)
            if not movie:
                continue
            payload_items.append(_item_payload(movie, rank, similarity, algo, similarity))
        payload = {
            "algo_version": ALGO_VERSION,
            "generated_at": generated_at,
            "items": payload_items,
        }
        pipe.set(f"rec:sim:{source}", json.dumps(payload, ensure_ascii=False), ex=ttl_similar)
        commands += 1
        if commands >= 500:
            pipe.execute()
            pipe = client.pipeline(transaction=False)
            commands = 0
    if commands:
        pipe.execute()

    logger.info(
        "redis warmup done users=%s similar_sources=%s hot=%s",
        len(grouped),
        len(grouped_sim),
        len(hot_items),
    )
    return len(grouped) + len(grouped_sim)


def _read_sql(name: str) -> str:
    path = Path(sql_dir()) / name
    if not path.exists():
        path = Path(__file__).resolve().parents[2] / "sql" / name
    return path.read_text(encoding="utf-8")


def _write_tsv(path: Path, rows: list[tuple[Any, ...]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            values = [
                ("" if value is None else str(value))
                .replace("\x01", " ")
                .replace("\n", " ")
                .replace("\t", " ")
                for value in row
            ]
            fh.write("\x01".join(values) + "\n")


def write_staging_and_load(
    recs: list[tuple[str, str, float, int, str]],
    similar: list[tuple[str, str, float, int, str]],
    metrics: dict[str, float],
    dt: str,
) -> bool:
    if not hive.is_available(timeout=2.0):
        logger.warning("hive unavailable, skip staging/ADS load")
        return False

    workdir = Path(tempfile.mkdtemp(prefix="movierec-staging-"))
    rec_path = workdir / f"rec_result_{dt}.tsv"
    sim_path = workdir / f"rec_similar_{dt}.tsv"
    eval_path = workdir / f"eval_report_{dt}.tsv"

    _write_tsv(
        rec_path,
        [(user, subject, score, rank, reason, ALGO_VERSION) for user, subject, score, rank, reason in recs],
    )
    _write_tsv(
        sim_path,
        [(source, target, similarity, rank, algo) for source, target, similarity, rank, algo in similar],
    )
    baseline = metrics.get("baseline_HitRate@10", 0.0)
    _write_tsv(
        eval_path,
        [
            (
                ALGO_VERSION,
                metric,
                value,
                baseline if metric == "HitRate@10" else 0.0,
                value - (baseline if metric == "HitRate@10" else 0.0),
            )
            for metric, value in metrics.items()
            if not metric.startswith("baseline_")
        ],
    )

    try:
        webhdfs = WebHDFS()
        for local_path, remote_dir in (
            (rec_path, f"/warehouse/staging/rec_result/dt={dt}"),
            (sim_path, f"/warehouse/staging/rec_similar/dt={dt}"),
            (eval_path, f"/warehouse/staging/eval_report/dt={dt}"),
        ):
            webhdfs.ensure_dir(remote_dir)
            webhdfs.upload(local_path, f"{remote_dir}/{local_path.name}")
        logger.info("staging uploaded dt=%s", dt)
    except (WebHDFSError, Exception) as exc:
        logger.warning("staging upload failed, skip ADS load: %s", exc)
        return False

    for table, path in (
        ("ods.stg_rec_result", f"/warehouse/staging/rec_result/dt={dt}"),
        ("ods.stg_rec_similar", f"/warehouse/staging/rec_similar/dt={dt}"),
        ("ods.stg_eval_report", f"/warehouse/staging/eval_report/dt={dt}"),
    ):
        try:
            hive.execute(
                f"ALTER TABLE {table} ADD IF NOT EXISTS PARTITION (dt='{dt}') LOCATION '{path}'"
            )
        except Exception as exc:
            logger.warning("add partition %s failed: %s", table, exc)

    hive.execute_script(_read_sql("03_ads_load.hql"), hivevars={"dt": dt})
    logger.info("ADS load done dt=%s", dt)
    return True


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MovieRec recommender")
    parser.add_argument("--dt", default=os.getenv("DT") or today_str())
    parser.add_argument("--skip-hive", action="store_true", help="只从 MySQL 读取数据")
    parser.add_argument("--skip-ads", action="store_true", help="不上传 HDFS / 不写 Hive ADS")
    parser.add_argument("--no-eval", action="store_true")
    parser.add_argument("--limit-users", type=int, default=0, help="调试：只生成前 N 个用户")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    dt = normalize_dt(args.dt)
    set_task("rec")
    started = time.time()
    log_dir("rec")
    logger.info("recommender start dt=%s", dt)

    with task_lock("rec", dt):
        with TaskRun("rec", dt) as task:
            dataset = load_dataset(prefer_hive=not args.skip_hive)
            if not dataset.movies:
                raise RuntimeError(
                    "dwd.dim_movie 为空：请先执行 python -m datasource.sync 拉取真实数据，再跑 ETL"
                )
            logger.info(
                "load movies=%s ratings=%s users=%s source=%s",
                len(dataset.movies),
                len(dataset.ratings),
                len(dataset.users),
                dataset.source,
            )

            matrix, user_ids, item_ids, _, _ = build_matrix(dataset)
            if args.limit_users:
                user_ids = user_ids[: args.limit_users]
                matrix = matrix[: len(user_ids)]
            logger.info("matrix users=%s items=%s nnz=%s", matrix.shape[0], matrix.shape[1], matrix.nnz)

            params = RecParams.from_config()
            cf_model = ItemCFModel(
                topk=int(cfg("rec.topk_neighbor", 50)),
                min_co_rating=int(cfg("rec.min_co_rating", 5)),
            ).fit(matrix)
            content_model = ContentModel(topk=int(cfg("rec.topk_neighbor", 50))).fit(
                build_content_tokens(dataset)
            )
            hot = hot_scores(dataset)

            recs = recommend_all(
                matrix,
                user_ids,
                item_ids,
                dataset.movies,
                cf_model,
                content_model,
                hot,
                params=params,
            )
            similar = similar_items(
                matrix,
                item_ids,
                dataset.movies,
                cf_model,
                content_model,
                topn=int(cfg("rec.similar_topn", 20)),
            )
            logger.info("generated recs=%s similar=%s", len(recs), len(similar))

            if args.no_eval:
                metrics: dict[str, float] = {}
            else:
                metrics = evaluate(
                    matrix,
                    user_ids,
                    item_ids,
                    dataset.movies,
                    cf_model,
                    content_model,
                    hot,
                    recs,
                    max_users=int(cfg("rec.eval_users", 1000)),
                )
                logger.info("eval metrics=%s", metrics)

            movie_rows = upsert_movies(dataset)
            rec_rows = write_recs(recs, dt)
            sim_rows = write_similar(similar, dt)
            review_rows = write_reviews()
            if metrics:
                write_eval(metrics, dt)
            logger.info("mysql written movies=%s recs=%s similar=%s reviews=%s",
                        movie_rows, rec_rows, sim_rows, review_rows)

            cached = write_redis(dataset, recs, similar, hot, item_ids)
            logger.info("redis written keys=%s", cached)

            if not args.skip_ads:
                write_staging_and_load(recs, similar, metrics, dt)

            chart_rows = write_charts(dt)
            logger.info("mysql charts=%s", chart_rows)

            task.set_rows(len(recs))
            logger.info("recommender done cost=%.1fs", time.time() - started)


if __name__ == "__main__":
    main()
