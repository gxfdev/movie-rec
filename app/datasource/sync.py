"""真实数据同步器：把 TMDB / MovieLens 的实时数据落到 ODS 层。

用法：
  # 只用 MovieLens（无需 API Key，完全离线可用）
  python -m datasource.sync --source movielens

  # TMDB 实时榜单 + 详情（需要 TMDB_API_KEY）
  python -m datasource.sync --source tmdb --pages 5

  # 两路合并：TMDB 提供元数据/海报，MovieLens 提供真实评分矩阵
  python -m datasource.sync --source both --pages 5

产出的 TSV 与爬虫完全同构（common/schema.py），因此下游 ETL / 推荐 / API 无需任何改动。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from common.config import cfg, env, env_int, raw_dir, today_str
from common.logging import get_logger, set_task
from common.schema import CREDIT_FIELDS, MOVIE_FIELDS, RATING_FIELDS, write_tsv
from common.tasks import TaskRun, normalize_dt
from common.webhdfs import WebHDFS
from datasource import movielens, tmdb

logger = get_logger("datasource.sync", component="crawler")


def _collect_tmdb(
    client: tmdb.TMDBClient,
    pages: int,
    window: str,
    ids: list[str],
    crawl_time: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    seen: list[str] = []
    if ids:
        seen = list(dict.fromkeys(ids))
    else:
        lists = [
            ("trending", client.trending(window=window, pages=pages)),
            ("popular", client.popular(pages=pages)),
            ("top_rated", client.top_rated(pages=pages)),
            ("now_playing", client.now_playing(pages=pages)),
        ]
        for name, iterator in lists:
            count = 0
            for item in iterator:
                movie_id = item.get("id")
                if movie_id and str(movie_id) not in seen:
                    seen.append(str(movie_id))
                    count += 1
            logger.info("TMDB 榜单 %s 收集 %s 部", name, count)

    movies: list[dict[str, Any]] = []
    credits: list[dict[str, Any]] = []
    for index, movie_id in enumerate(seen, start=1):
        try:
            payload = client.movie(movie_id)
            movie_row, credit_rows = tmdb.to_ods_rows(payload, crawl_time)
        except tmdb.TMDBError as exc:
            logger.warning("TMDB 影片 %s 跳过：%s", movie_id, exc)
            continue
        movies.append(movie_row)
        credits.extend(credit_rows)
        if index % 50 == 0:
            logger.info("TMDB 详情进度 %s/%s", index, len(seen))
    return movies, credits


def _filter_ratings(ratings: list[dict[str, Any]], valid: set[str]) -> list[dict[str, Any]]:
    return [row for row in ratings if row["subject_id"] in valid]


def run(
    source: str,
    dt: str,
    pages: int,
    window: str,
    ids: list[str],
    dataset: str | None,
    min_ratings: int,
    upload: bool,
    min_user_ratings: int | None = None,
) -> dict[str, int]:
    crawl_time = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
    movies: list[dict[str, Any]] = []
    credits: list[dict[str, Any]] = []
    ratings: list[dict[str, Any]] = []

    if source in ("tmdb", "both"):
        client = tmdb.TMDBClient()
        client.ping()
        movies, credits = _collect_tmdb(client, pages, window, ids, crawl_time)

    if source in ("movielens", "both"):
        directory = movielens.ensure_dataset(
            dataset
            or env("MOVIELENS_DIR", str(cfg("datasource.movielens.dir", "/data/movielens")))
            or "/data/movielens"
        )
        ml_movies, ml_credits, ml_ratings, stats = movielens.load(
            directory,
            dt,
            min_ratings=min_ratings,
            min_user_ratings=min_user_ratings,
            crawl_time=crawl_time,
        )
        if source == "movielens":
            movies, credits, ratings = ml_movies, ml_credits, ml_ratings
        else:
            # 合并模式：以 TMDB 元数据为主，MovieLens 只补评分；
            # 没有 TMDB 记录的影片用 MovieLens 自身元数据兜底
            known = {row["subject_id"] for row in movies}
            extra = [row for row in ml_movies if row["subject_id"] not in known]
            movies.extend(extra)
            valid = {row["subject_id"] for row in movies}
            ratings = _filter_ratings(ml_ratings, valid)
            logger.info(
                "合并模式：TMDB %s 部 + MovieLens 补充 %s 部，评分 %s 条",
                len(known), len(extra), len(ratings),
            )

    if not movies:
        raise SystemExit("没有获取到任何影片数据，请检查数据源配置（TMDB_API_KEY / MovieLens 数据集）")

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = Path(raw_dir()) / f"dt={dt}"
    target.mkdir(parents=True, exist_ok=True)

    files = {
        "movie": (target / f"movie_{run_id}.tsv", movies, MOVIE_FIELDS),
        "movie_credit": (target / f"movie_credit_{run_id}.tsv", credits, CREDIT_FIELDS),
        "user_rating": (target / f"user_rating_{run_id}.tsv", ratings, RATING_FIELDS),
    }
    counts: dict[str, int] = {}
    for name, (path, rows, fields) in files.items():
        counts[name] = write_tsv(path, rows, fields)
        logger.info("落盘 %s -> %s (%s 行)", name, path, counts[name])

    if upload:
        try:
            client_hdfs = WebHDFS()
        except Exception as exc:  # noqa: BLE001
            logger.warning("WebHDFS 不可用，数据保留在本地：%s", exc)
        else:
            for name, (path, _, _) in files.items():
                remote_dir = f"/warehouse/ods/{name}/dt={dt}"
                try:
                    client_hdfs.ensure_dir(remote_dir)
                    client_hdfs.upload(path, f"{remote_dir}/{path.name}")
                except Exception as exc:  # noqa: BLE001
                    logger.warning("上传 %s 失败：%s", name, exc)

    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MovieRec 真实数据同步")
    parser.add_argument("--source", choices=("tmdb", "movielens", "both"), default="movielens")
    parser.add_argument("--dt", default=today_str())
    parser.add_argument("--pages", type=int, default=3, help="每个 TMDB 榜单抓取页数（每页 20 部）")
    parser.add_argument("--window", choices=("day", "week"), default="day")
    parser.add_argument("--ids", default="", help="指定 TMDB 影片 ID，逗号分隔")
    parser.add_argument("--dataset", default="", help="MovieLens 数据集目录或 zip 路径")
    parser.add_argument("--min-ratings", type=int, default=env_int("MOVIELENS_MIN_RATINGS", 20))
    parser.add_argument("--min-user-ratings", type=int, default=0, help="0 表示用配置默认值")
    parser.add_argument("--no-upload", action="store_true", help="只落本地，不上传 HDFS")
    args = parser.parse_args(argv)

    set_task("datasource")
    dt = normalize_dt(args.dt)
    ids = [item.strip() for item in args.ids.split(",") if item.strip()]

    with TaskRun("datasource", dt) as task:
        counts = run(
            source=args.source,
            dt=dt,
            pages=args.pages,
            window=args.window,
            ids=ids,
            dataset=args.dataset or None,
            min_ratings=args.min_ratings,
            upload=not args.no_upload,
            min_user_ratings=args.min_user_ratings or None,
        )
        task.set_rows(counts.get("movie", 0))
    logger.info("同步完成 counts=%s", counts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
