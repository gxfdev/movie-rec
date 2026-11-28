"""把 MySQL 中的推荐快照预热到 Redis。

python -m rec.warm_cache --dt 2026-11-28
"""

from __future__ import annotations

import argparse
import json
import logging
import os
from collections import defaultdict
from datetime import datetime

from common import mysql
from common.config import cfg, today_str
from common.logging import get_logger, set_task
from common.redis_client import get_redis
from common.tasks import TaskRun, normalize_dt, task_lock
from common.text import to_list

logger = get_logger("rec.warm_cache", component="rec")
ALGO_VERSION = str(cfg("rec.algo_version", "hybrid-v1.2"))


def _movie(row: dict) -> dict:
    return {
        "subject_id": str(row["subject_id"]),
        "title": row.get("title") or "未知影片",
        "year": row.get("year"),
        "genres": to_list(row.get("genres")),
        "rating": float(row["score"]) if row.get("score") is not None else None,
        "rating_count": int(row["rating_count"]) if row.get("rating_count") is not None else None,
        "cover_url": row.get("cover_url") or "",
    }


def _payload(movie: dict, rank: int, score: float, reason: str, similarity: float | None = None) -> dict:
    item = {
        "rank": rank,
        "subject_id": movie["subject_id"],
        "title": movie["title"],
        "year": movie.get("year"),
        "score": round(float(score), 4),
        "reason": reason,
        "genres": movie.get("genres", []),
        "rating": movie.get("rating"),
        "rating_count": movie.get("rating_count"),
        "cover_url": movie.get("cover_url", ""),
    }
    if similarity is not None:
        item["similarity"] = round(float(similarity), 4)
    return item


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MovieRec Redis cache warmup")
    parser.add_argument("--dt", default=os.getenv("DT") or "")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    set_task("warm_cache")
    dt = normalize_dt(args.dt) if args.dt else None
    with task_lock("warm_cache", dt or today_str()):
        with TaskRun("warm_cache", dt or today_str()) as task:
            if dt is None:
                latest = mysql.query_one("SELECT MAX(dt) AS dt FROM rec_result")
                if not latest or not latest.get("dt"):
                    logger.warning("no rec_result rows, only hot cache will be written")
                    dt = today_str()
                else:
                    dt = str(latest["dt"])

            movies = {}
            for row in mysql.query(
                "SELECT subject_id,title,year,genres,score,rating_count,cover_url FROM movie_snapshot"
            ):
                movies[str(row["subject_id"])] = _movie(row)

            recs = mysql.query(
                """
                SELECT user_id, subject_id, score, rank_no, reason
                FROM rec_result WHERE dt=%s ORDER BY user_id, rank_no
                """,
                (dt,),
            )
            grouped: dict[str, list[dict]] = defaultdict(list)
            for row in recs:
                movie = movies.get(str(row["subject_id"]))
                if movie:
                    grouped[str(row["user_id"])].append(
                        _payload(movie, int(row["rank_no"]), float(row["score"]), str(row["reason"]))
                    )

            similar_rows = mysql.query(
                """
                SELECT subject_id, sim_subject_id, similarity, rank_no, algo
                FROM rec_similar WHERE dt=%s ORDER BY subject_id, rank_no
                """,
                (dt,),
            )
            grouped_sim: dict[str, list[dict]] = defaultdict(list)
            for row in similar_rows:
                movie = movies.get(str(row["sim_subject_id"]))
                if movie:
                    grouped_sim[str(row["subject_id"])].append(
                        _payload(
                            movie,
                            int(row["rank_no"]),
                            float(row["similarity"]),
                            str(row["algo"]),
                            float(row["similarity"]),
                        )
                    )

            client = get_redis()
            generated_at = datetime.now().isoformat(timespec="seconds")
            ttl_user = int(cfg("api.cache_ttl_user", 21600))
            ttl_similar = int(cfg("api.cache_ttl_similar", 86400))
            ttl_hot = int(cfg("api.cache_ttl_hot", 3600))

            pipe = client.pipeline(transaction=False)
            count = 0
            for user, items in grouped.items():
                pipe.set(
                    f"rec:u:{user}",
                    json.dumps(
                        {"algo_version": ALGO_VERSION, "generated_at": generated_at, "items": items},
                        ensure_ascii=False,
                    ),
                    ex=ttl_user,
                )
                count += 1
                if count % 500 == 0:
                    pipe.execute()
                    pipe = client.pipeline(transaction=False)
            for source, items in grouped_sim.items():
                pipe.set(
                    f"rec:sim:{source}",
                    json.dumps(
                        {"algo_version": ALGO_VERSION, "generated_at": generated_at, "items": items},
                        ensure_ascii=False,
                    ),
                    ex=ttl_similar,
                )
                count += 1
                if count % 500 == 0:
                    pipe.execute()
                    pipe = client.pipeline(transaction=False)

            # 「热门」按评价人数排：这才是"大家都在看"，也能压掉评分人数很少的新片
            hot_rows = mysql.query(
                "SELECT subject_id,title,year,genres,score,rating_count,cover_url FROM movie_snapshot "
                "WHERE score IS NOT NULL ORDER BY rating_count DESC, score DESC LIMIT 200"
            )
            hot_items = []
            for rank, row in enumerate(hot_rows, start=1):
                movie = _movie(row)
                hot_items.append(
                    _payload(movie, rank, (movie.get("rating") or 0.0) / 10.0, "hot")
                )
            pipe.set(
                "rec:hot:global",
                json.dumps(
                    {"algo_version": ALGO_VERSION, "generated_at": generated_at, "items": hot_items},
                    ensure_ascii=False,
                ),
                ex=ttl_hot,
            )
            pipe.execute()

            task.set_rows(count)
            logger.info(
                "warm cache done dt=%s users=%s similar=%s hot=%s",
                dt,
                len(grouped),
                len(grouped_sim),
                len(hot_items),
            )


if __name__ == "__main__":
    main()
