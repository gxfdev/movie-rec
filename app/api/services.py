"""API 数据访问与三级降级：Redis -> MySQL -> 热度/内容兜底。"""

from __future__ import annotations

import json
import logging
from typing import Any, Iterable

from common import mysql
from common.config import cfg
from common.redis_client import get_redis, get_json
from common.text import safe_float, safe_int, split_multi, to_list

logger = logging.getLogger(__name__)

MOVIE_FIELDS = (
    "subject_id,title,original_title,year,genres,directors,actors,countries,"
    "languages,duration_min,score,rating_count,cover_url,detail_url,intro"
)


# 豆瓣对未上映的新片会把简介字段直接写成这几个字，不是简介
_EMPTY_INTRO = {"", "暂无简介", "暂无剧情简介", "暂无"}


def clean_intro(value: Any) -> str:
    text = str(value or "").strip()
    return "" if text in _EMPTY_INTRO else text


def _as_list(value: Any) -> list[str]:
    return to_list(value)


def parse_movie(row: dict[str, Any]) -> dict[str, Any]:
    """把 MySQL 行或 Redis hash 统一成 API 影片结构。"""
    rating = row.get("rating", row.get("score"))
    return {
        "subject_id": str(row.get("subject_id", "")),
        "title": str(row.get("title") or "未知影片"),
        "original_title": row.get("original_title") or "",
        "year": safe_int(row.get("year")),
        "genres": _as_list(row.get("genres")),
        "directors": _as_list(row.get("directors")),
        "actors": _as_list(row.get("actors")),
        "countries": _as_list(row.get("countries")),
        "languages": _as_list(row.get("languages")),
        "duration_min": safe_int(row.get("duration_min")),
        "rating": safe_float(rating),
        "rating_count": safe_int(row.get("rating_count"), 0) or 0,
        "cover_url": row.get("cover_url") or "",
        "detail_url": row.get("detail_url") or "",
        "intro": clean_intro(row.get("intro")),
    }


def movie_to_item(
    movie: dict[str, Any],
    rank: int,
    score: float,
    reason: str,
    similarity: float | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {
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


def _cache_movie(movie: dict[str, Any]) -> None:
    if not movie.get("subject_id"):
        return
    try:
        client = get_redis()
        mapping = {
            "subject_id": movie["subject_id"],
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
        }
        client.hset(f"movie:{movie['subject_id']}", mapping=mapping)
        client.expire(f"movie:{movie['subject_id']}", int(cfg("api.cache_ttl_similar", 86400)))
    except Exception:
        pass


def get_movie(subject_id: str) -> dict[str, Any] | None:
    try:
        cached = get_redis().hgetall(f"movie:{subject_id}")
        if cached and cached.get("title"):
            return parse_movie(cached)
    except Exception:
        pass
    row = mysql.query_one(
        f"SELECT {MOVIE_FIELDS} FROM movie_snapshot WHERE subject_id=%s",
        (subject_id,),
    )
    if not row:
        return None
    movie = parse_movie(row)
    _cache_movie(movie)
    return movie


def get_movies_batch(subject_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    ids = list(dict.fromkeys(str(x) for x in subject_ids if x))
    result: dict[str, dict[str, Any]] = {}
    if not ids:
        return result

    try:
        client = get_redis()
        pipe = client.pipeline(transaction=False)
        for subject_id in ids:
            pipe.hgetall(f"movie:{subject_id}")
        for subject_id, cached in zip(ids, pipe.execute()):
            if cached and cached.get("title"):
                result[subject_id] = parse_movie(cached)
    except Exception:
        pass

    missing = [subject_id for subject_id in ids if subject_id not in result]
    for start in range(0, len(missing), 500):
        chunk = missing[start : start + 500]
        placeholders = ",".join(["%s"] * len(chunk))
        rows = mysql.query(
            f"SELECT {MOVIE_FIELDS} FROM movie_snapshot WHERE subject_id IN ({placeholders})",
            chunk,
        )
        for row in rows:
            movie = parse_movie(row)
            result[movie["subject_id"]] = movie
            _cache_movie(movie)
    return result


def _normalize_cached_items(items: Any, reason_default: str) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    ids = [str(item.get("subject_id")) for item in items if isinstance(item, dict) and item.get("subject_id")]
    try:
        movies = get_movies_batch(ids)
    except Exception:
        movies = {}
    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(items, start=1):
        if isinstance(item, str):
            movie = movies.get(item)
            if movie:
                normalized.append(movie_to_item(movie, index, 0.0, reason_default))
            continue
        if not isinstance(item, dict):
            continue
        subject_id = str(item.get("subject_id") or "")
        movie = movies.get(subject_id)
        if not movie and item.get("title"):
            movie = parse_movie(item)
        if not movie:
            continue
        normalized.append(
            movie_to_item(
                movie,
                int(item.get("rank") or index),
                float(item.get("score") or 0.0),
                str(item.get("reason") or reason_default),
                item.get("similarity"),
            )
        )
    normalized.sort(key=lambda x: x["rank"])
    return normalized


def get_hot(limit: int = 20) -> list[dict[str, Any]]:
    payload = get_json("rec:hot:global")
    if isinstance(payload, dict):
        items = _normalize_cached_items(payload.get("items"), "hot")
    else:
        items = _normalize_cached_items(payload, "hot")
    if items:
        return items[:limit]

    try:
        rows = mysql.query(
            f"SELECT {MOVIE_FIELDS} FROM movie_snapshot "
            "WHERE score IS NOT NULL ORDER BY rating_count DESC, score DESC LIMIT %s",
            (limit,),
        )
    except Exception:
        rows = []
    result = []
    for index, row in enumerate(rows, start=1):
        movie = parse_movie(row)
        rating = movie.get("rating") or 0.0
        result.append(movie_to_item(movie, index, rating / 10.0, "hot"))
    return result


CHART_KEYS = {
    "movie_real_time_hotest": "实时热门",
    "movie_weekly_best": "一周口碑榜",
    "movie_top250": "豆瓣 Top250",
    "movie_hot_gaia": "热门电影",
    "movie_showing": "正在热映",
    "movie_new": "新片榜",
}


def get_chart(chart_key: str, limit: int = 10) -> dict[str, Any]:
    """豆瓣榜单实时名次。

    数据链路是 采集 -> HDFS(ods_movie_chart) -> Hive(ads.chart_movie) ->
    MySQL(movie_chart)，所以线上只读一张带主键的小表，名次就是豆瓣当天的名次。
    榜单还没跑过时返回空列表，前端会退回按评分的热门榜，不会白屏。
    """
    try:
        rows = mysql.query(
            "SELECT chart_key, chart_name, rank_no, subject_id FROM movie_chart "
            "WHERE chart_key=%s ORDER BY rank_no ASC LIMIT %s",
            (chart_key, max(1, min(limit, 50))),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("chart query failed key=%s: %s", chart_key, exc)
        return {"chart_key": chart_key, "chart_name": CHART_KEYS.get(chart_key, ""), "items": []}

    if not rows:
        return {"chart_key": chart_key, "chart_name": CHART_KEYS.get(chart_key, ""), "items": []}

    movies = get_movies_batch([str(row["subject_id"]) for row in rows])
    items: list[dict[str, Any]] = []
    for row in rows:
        subject_id = str(row["subject_id"])
        movie = movies.get(subject_id)
        if not movie:
            continue
        rank = safe_int(row.get("rank_no"), len(items) + 1) or len(items) + 1
        items.append(movie_to_item(movie, rank, (movie.get("rating") or 0.0) / 10.0, "chart"))
    items.sort(key=lambda item: item["rank"])

    return {
        "chart_key": chart_key,
        "chart_name": str(rows[0].get("chart_name") or CHART_KEYS.get(chart_key, "")),
        "items": items,
    }


def get_user_recs(user_id: str) -> dict[str, Any] | None:
    payload = get_json(f"rec:u:{user_id}")
    if isinstance(payload, dict):
        items = _normalize_cached_items(payload.get("items"), "cf")
        if items:
            return {
                "items": items,
                "algo_version": payload.get("algo_version") or cfg("rec.algo_version", "hybrid-v1.2"),
                "source": "cache",
            }

    try:
        latest = mysql.query_one(
            "SELECT MAX(dt) AS dt FROM rec_result WHERE user_id=%s",
            (user_id,),
        )
        if not latest or not latest.get("dt"):
            return None
        dt = latest["dt"]
        rows = mysql.query(
            """
            SELECT subject_id, score, rank_no, reason, algo_ver
            FROM rec_result
            WHERE user_id=%s AND dt=%s
            ORDER BY rank_no ASC
            """,
            (user_id, dt),
        )
    except Exception:
        return None
    if not rows:
        return None
    movies = get_movies_batch([row["subject_id"] for row in rows])
    items = []
    for row in rows:
        movie = movies.get(str(row["subject_id"]))
        if not movie:
            continue
        items.append(
            movie_to_item(
                movie,
                int(row["rank_no"]),
                float(row["score"]),
                str(row["reason"]),
            )
        )
    if not items:
        return None
    return {
        "items": items,
        "algo_version": str(rows[0].get("algo_ver") or cfg("rec.algo_version", "hybrid-v1.2")),
        "source": "mysql",
    }


def _content_similarity(source: dict[str, Any], candidate: dict[str, Any]) -> float:
    def jaccard(left: list[str], right: list[str]) -> float:
        a, b = set(left), set(right)
        if not a or not b:
            return 0.0
        return len(a & b) / len(a | b)

    genre = jaccard(source.get("genres", []), candidate.get("genres", []))
    director = jaccard(source.get("directors", []), candidate.get("directors", []))
    actor = jaccard(source.get("actors", [])[:5], candidate.get("actors", [])[:5])
    rating = (candidate.get("rating") or 0.0) / 10.0
    return 0.60 * genre + 0.25 * director + 0.15 * actor + 0.05 * rating


def content_similar(subject_id: str, limit: int = 10) -> list[dict[str, Any]]:
    source = get_movie(subject_id)
    if not source:
        return []
    clauses: list[str] = []
    params: list[Any] = [subject_id]
    for genre in source.get("genres", [])[:3]:
        clauses.append("FIND_IN_SET(%s, REPLACE(genres,'|',',')) > 0")
        params.append(genre)
    for director in source.get("directors", [])[:2]:
        clauses.append("directors LIKE %s")
        params.append(f"%{director}%")
    where = " OR ".join(clauses) if clauses else "1=1"
    rows = mysql.query(
        f"SELECT {MOVIE_FIELDS} FROM movie_snapshot "
        f"WHERE subject_id <> %s AND ({where}) "
        "ORDER BY score DESC, rating_count DESC LIMIT 300",
        params,
    )
    if not rows:
        rows = mysql.query(
            f"SELECT {MOVIE_FIELDS} FROM movie_snapshot "
            "WHERE subject_id <> %s ORDER BY score DESC, rating_count DESC LIMIT 60",
            (subject_id,),
        )
    scored: list[tuple[float, dict[str, Any]]] = []
    for row in rows:
        candidate = parse_movie(row)
        similarity = _content_similarity(source, candidate)
        if similarity > 0:
            scored.append((similarity, candidate))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [
        movie_to_item(movie, index, similarity, "content", similarity)
        for index, (similarity, movie) in enumerate(scored[:limit], start=1)
    ]


def get_similar(subject_id: str, limit: int = 10) -> list[dict[str, Any]]:
    payload = get_json(f"rec:sim:{subject_id}")
    if isinstance(payload, dict):
        items = _normalize_cached_items(payload.get("items"), "content")
    else:
        items = _normalize_cached_items(payload, "content")
    if items:
        return items[:limit]

    try:
        latest = mysql.query_one(
            "SELECT MAX(dt) AS dt FROM rec_similar WHERE subject_id=%s",
            (subject_id,),
        )
        if latest and latest.get("dt"):
            rows = mysql.query(
                """
                SELECT sim_subject_id, similarity, rank_no, algo
                FROM rec_similar
                WHERE subject_id=%s AND dt=%s
                ORDER BY rank_no ASC
                """,
                (subject_id, latest["dt"]),
            )
            movies = get_movies_batch([row["sim_subject_id"] for row in rows])
            items = []
            for row in rows:
                movie = movies.get(str(row["sim_subject_id"]))
                if not movie:
                    continue
                items.append(
                    movie_to_item(
                        movie,
                        int(row["rank_no"]),
                        float(row["similarity"]),
                        str(row["algo"] or "content"),
                        float(row["similarity"]),
                    )
                )
            if items:
                return items[:limit]
    except Exception:
        pass

    return content_similar(subject_id, limit)


# 高分榜用贝叶斯加权分，而不是裸的 score。
# 裸排序会把「9.6 分 / 99 人评价」的新片顶到最前面，压过「9.5 分 / 250 万人评价」的
# 经典片——评分人数越少，分数越不可信。这里按 IMDb 的做法把先验平均分拉进来：
#     加权分 = v/(v+m) * score + m/(v+m) * 先验均分
# m=800 表示「要有 800 人打分，才让自己的分数占一半权重」。
_WEIGHTED_SCORE = (
    "(CASE WHEN rating_count IS NULL OR rating_count <= 0 THEN 0 "
    "ELSE (rating_count/(rating_count+800.0))*score + (800.0/(rating_count+800.0))*7.0 END)"
)
ORDER_BY = {
    "score": f"{_WEIGHTED_SCORE} DESC, score DESC",
    "hot": "rating_count DESC, score DESC",
    "new": "year DESC, rating_count DESC",
    "rating": "rating_count DESC",
}


def search_movies(
    q: str | None = None,
    genre: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    min_score: float | None = None,
    page: int = 1,
    size: int = 20,
    sort: str = "score",
    has_cover: bool = False,
) -> dict[str, Any]:
    page = max(1, int(page or 1))
    size = max(1, min(int(size or 20), 100))
    where = ["1=1"]
    params: list[Any] = []
    if q:
        like = f"%{q.strip()}%"
        where.append("(title LIKE %s OR original_title LIKE %s OR directors LIKE %s OR actors LIKE %s)")
        params.extend([like, like, like, like])
    if genre:
        where.append("FIND_IN_SET(%s, REPLACE(genres,'|',',')) > 0")
        params.append(genre.strip())
    if year_from:
        where.append("year >= %s")
        params.append(int(year_from))
    if year_to:
        where.append("year <= %s")
        params.append(int(year_to))
    if min_score is not None:
        where.append("score >= %s")
        params.append(float(min_score))
    if has_cover:
        # 首页的横向片单必须是能出图的，否则整排空白海报比少几部更难看
        where.append("cover_url IS NOT NULL AND cover_url <> ''")
    clause = " AND ".join(where)

    total_row = mysql.query_one(f"SELECT COUNT(*) AS cnt FROM movie_snapshot WHERE {clause}", params)
    total = int(total_row["cnt"]) if total_row else 0
    offset = (page - 1) * size
    order = ORDER_BY.get((sort or "score").lower(), ORDER_BY["score"])
    rows = mysql.query(
        f"SELECT {MOVIE_FIELDS} FROM movie_snapshot WHERE {clause} "
        f"ORDER BY {order}, title ASC LIMIT %s OFFSET %s",
        params + [size, offset],
    )
    return {
        "items": [parse_movie(row) for row in rows],
        "total": total,
        "page": page,
        "size": size,
        "pages": (total + size - 1) // size if total else 0,
    }


def get_reviews(subject_id: str, limit: int = 6) -> list[dict[str, Any]]:
    """真实短评摘要，来自 DWD 层 user_rating.comment_digest。表不存在时静默返回空。"""
    try:
        rows = mysql.query(
            "SELECT excerpt, useful_count, comment_time FROM movie_review "
            "WHERE subject_id=%s ORDER BY useful_count DESC LIMIT %s",
            (subject_id, limit),
        )
    except Exception:
        return []
    return [
        {
            "excerpt": str(row.get("excerpt") or ""),
            "useful_count": int(row.get("useful_count") or 0),
            "date": str(row.get("comment_time") or "")[:10],
        }
        for row in rows
        if row.get("excerpt")
    ]


def genre_stats(limit: int = 14) -> list[dict[str, Any]]:
    """类型分布，供发现页展示。片库只有千级，直接全表扫描后计数即可。"""
    cached = get_json("meta:genres")
    if isinstance(cached, list) and cached:
        return cached[:limit]
    rows = mysql.query("SELECT genres FROM movie_snapshot WHERE genres IS NOT NULL AND genres <> ''")
    counter: dict[str, int] = {}
    for row in rows:
        for genre in split_multi(row.get("genres")):
            genre = genre.strip()
            if genre:
                counter[genre] = counter.get(genre, 0) + 1
    items = [{"name": name, "count": count} for name, count in sorted(counter.items(), key=lambda kv: -kv[1])]
    try:
        get_redis().setex("meta:genres", 600, json.dumps(items, ensure_ascii=False))
    except Exception:
        pass
    return items[:limit]


def list_behaviors(user_id: str, limit: int = 60) -> list[dict[str, Any]]:
    rows = mysql.query(
        "SELECT subject_id, action, value, act_date FROM app_behavior "
        "WHERE user_id=%s ORDER BY id DESC LIMIT %s",
        (user_id, limit),
    )
    if not rows:
        return []
    movies = get_movies_batch([str(row["subject_id"]) for row in rows])
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        subject_id = str(row["subject_id"])
        if subject_id in seen:
            continue
        movie = movies.get(subject_id)
        if not movie:
            continue
        seen.add(subject_id)
        item = movie_to_item(movie, len(items) + 1, 0.0, str(row["action"]))
        item["action"] = str(row["action"])
        item["value"] = int(row["value"] or 0)
        item["date"] = str(row["act_date"] or "")
        items.append(item)
    return items


def save_behavior(user_id: str, subject_id: str, action: str, value: int) -> None:
    if action == "rate":
        value = max(1, min(int(value), 5))
    else:
        value = 1
    mysql.execute(
        """
        INSERT INTO app_behavior (user_id, subject_id, action, value, act_date)
        VALUES (%s, %s, %s, %s, CURDATE())
        ON DUPLICATE KEY UPDATE value=VALUES(value), created_at=NOW()
        """,
        (user_id, subject_id, action, value),
    )
    if action in {"favorite", "rate"}:
        remove_cached_item(user_id, subject_id)


def remove_cached_item(user_id: str, subject_id: str) -> None:
    key = f"rec:u:{user_id}"
    try:
        client = get_redis()
        raw = client.get(key)
        if raw:
            payload = json.loads(raw)
            items = payload.get("items", []) if isinstance(payload, dict) else payload
            if isinstance(items, list):
                kept = [
                    item
                    for item in items
                    if str(item.get("subject_id") if isinstance(item, dict) else item) != str(subject_id)
                ]
                if isinstance(payload, dict):
                    payload["items"] = kept
                else:
                    payload = kept
                ttl = client.ttl(key)
                client.set(key, json.dumps(payload, ensure_ascii=False), ex=max(int(ttl), 60))
        client.sadd(f"rec:seen:{user_id}", subject_id)
        client.expire(f"rec:seen:{user_id}", 30 * 86400)
    except Exception:
        pass


def get_seen_ids(user_id: str) -> set[str]:
    seen: set[str] = set()
    try:
        seen.update(str(x) for x in get_redis().smembers(f"rec:seen:{user_id}"))
    except Exception:
        pass
    try:
        rows = mysql.query(
            "SELECT DISTINCT subject_id FROM app_behavior WHERE user_id=%s AND action IN ('favorite','rate')",
            (user_id,),
        )
        seen.update(str(row["subject_id"]) for row in rows)
    except Exception:
        pass
    return seen


def get_stats() -> dict[str, Any]:
    # rating_count 是豆瓣的"多少人评价"，累加会得到三亿这种数字，别拿它当评分条数。
    # 站内真实评分条数单独从 user_rating 数，豆瓣累计评分数另给一个字段。
    movie = mysql.query_one(
        "SELECT COUNT(*) AS movies, COALESCE(SUM(rating_count),0) AS douban_ratings, "
        "MAX(updated_at) AS updated_at FROM movie_snapshot"
    ) or {}
    # 站内行为数（收藏 + 评分）比豆瓣评分数小几个量级，单独给一个字段
    try:
        behavior_row = mysql.query_one("SELECT COUNT(*) AS ratings FROM app_behavior") or {}
    except Exception:
        behavior_row = {}
    users = mysql.query_one("SELECT COUNT(*) AS users FROM app_user") or {}
    tasks = mysql.query_one(
        "SELECT COUNT(*) AS runs FROM task_run WHERE started_at >= DATE_SUB(NOW(), INTERVAL 7 DAY)"
    ) or {}
    # 页面上的「更新于」要跟着 15 分钟一次的热榜同步走：取快照时间与同步时间的较大者
    updated_at = str(movie["updated_at"]) if movie.get("updated_at") else None
    try:
        sync_row = mysql.query_one(
            "SELECT MAX(finished_at) AS last_sync FROM sync_log WHERE job='chart_sync'"
        )
        last_sync = str(sync_row["last_sync"]) if sync_row and sync_row.get("last_sync") else None
    except Exception:
        last_sync = None
    updated_at = max(filter(None, [updated_at, last_sync])) if (updated_at or last_sync) else None
    return {
        "movies": int(movie.get("movies") or 0),
        "ratings": int(behavior_row.get("ratings") or 0),
        "douban_ratings": int(movie.get("douban_ratings") or 0),
        "users": int(users.get("users") or 0),
        "task_runs_7d": int(tasks.get("runs") or 0),
        "updated_at": updated_at,
        "last_sync": last_sync,
    }


def get_eval_latest() -> dict[str, Any]:
    latest = mysql.query_one("SELECT MAX(dt) AS dt FROM eval_report")
    if not latest or not latest.get("dt"):
        return {"dt": None, "metrics": []}
    rows = mysql.query(
        "SELECT dt, algo_ver, metric, metric_value, baseline_value, delta "
        "FROM eval_report WHERE dt=%s ORDER BY id",
        (latest["dt"],),
    )
    return {"dt": str(latest["dt"]), "metrics": rows}


def get_tasks(limit: int = 20) -> list[dict[str, Any]]:
    return mysql.query(
        "SELECT task_name, dt, status, rows_affect, started_at, finished_at, err_msg "
        "FROM task_run ORDER BY id DESC LIMIT %s",
        (max(1, min(limit, 100)),),
    )
