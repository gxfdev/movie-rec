"""推荐训练数据加载与特征构建。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from scipy.sparse import csr_matrix

from common import hive, mysql
from common.config import cfg
from common.text import safe_float, safe_int, to_list

logger = logging.getLogger(__name__)

MOVIE_SQL = """
SELECT subject_id, title, original_title, release_year, genres, directors, actors,
       countries, languages, duration_min, douban_score, score_count, cover_url,
       detail_url, intro
FROM dwd.dim_movie
"""

RATING_SQL = """
SELECT user_hash, subject_id, rating
FROM dwd.fact_user_rating
WHERE rating BETWEEN 1 AND 5
"""

STATS_SQL = """
SELECT subject_id, rating_cnt, avg_rating, bayes_score
FROM dws.movie_stats
"""


@dataclass
class Dataset:
    movies: dict[str, dict[str, Any]] = field(default_factory=dict)
    ratings: list[tuple[str, str, float]] = field(default_factory=list)
    stats: dict[str, dict[str, float]] = field(default_factory=dict)
    users: list[str] = field(default_factory=list)
    source: str = "none"

    @property
    def item_ids(self) -> list[str]:
        return sorted(self.movies)

    def rating_count(self) -> int:
        return len(self.ratings)


def _normalize_movie(row: dict[str, Any], stats: dict[str, dict[str, float]] | None = None) -> dict[str, Any]:
    subject_id = str(row.get("subject_id") or "")
    stat = (stats or {}).get(subject_id, {})
    rating = safe_float(stat.get("avg_rating"))
    if rating is None:
        rating = safe_float(row.get("douban_score", row.get("score")))
    rating_count = safe_int(stat.get("rating_cnt"), safe_int(row.get("score_count", row.get("rating_count")), 0))
    return {
        "subject_id": subject_id,
        "title": str(row.get("title") or "未知影片"),
        "original_title": str(row.get("original_title") or ""),
        "year": safe_int(row.get("release_year", row.get("year"))),
        "genres": to_list(row.get("genres")),
        "directors": to_list(row.get("directors")),
        "actors": to_list(row.get("actors")),
        "countries": to_list(row.get("countries")),
        "languages": to_list(row.get("languages")),
        "duration_min": safe_int(row.get("duration_min")),
        "rating": rating,
        "rating_count": int(rating_count or 0),
        "cover_url": str(row.get("cover_url") or ""),
        "detail_url": str(row.get("detail_url") or ""),
        "intro": str(row.get("intro") or "")[:2000],
    }


def _stats_from_ratings(ratings: list[tuple[str, str, float]]) -> dict[str, dict[str, float]]:
    grouped: dict[str, list[float]] = {}
    for _, subject_id, rating in ratings:
        grouped.setdefault(subject_id, []).append(float(rating))
    m = float(cfg("rec.bayes_m", 500))
    c = float(cfg("rec.bayes_c", 6.9))
    result: dict[str, dict[str, float]] = {}
    for subject_id, values in grouped.items():
        count = len(values)
        avg10 = (sum(values) / count) * 2.0
        bayes = (count / (count + m)) * avg10 + (m / (count + m)) * c
        result[subject_id] = {
            "rating_cnt": float(count),
            "avg_rating": avg10,
            "bayes_score": bayes,
        }
    return result


def load_from_hive() -> Dataset | None:
    try:
        movies_df = hive.query_df(MOVIE_SQL)
        ratings_df = hive.query_df(RATING_SQL)
        try:
            stats_df = hive.query_df(STATS_SQL)
            stats_rows = stats_df.to_dict("records")
        except Exception:
            stats_rows = []
        if movies_df.empty:
            return None
        stats: dict[str, dict[str, float]] = {}
        for row in stats_rows:
            subject_id = str(row.get("subject_id") or "")
            if not subject_id:
                continue
            stats[subject_id] = {
                "rating_cnt": float(safe_int(row.get("rating_cnt"), 0) or 0),
                "avg_rating": float(safe_float(row.get("avg_rating"), 0.0) or 0.0),
                "bayes_score": float(safe_float(row.get("bayes_score"), 0.0) or 0.0),
            }
        movies: dict[str, dict[str, Any]] = {}
        for row in movies_df.to_dict("records"):
            movie = _normalize_movie(row, stats)
            if movie["subject_id"]:
                movies[movie["subject_id"]] = movie
        ratings: list[tuple[str, str, float]] = []
        for row in ratings_df.to_dict("records"):
            user = str(row.get("user_hash") or "")
            subject_id = str(row.get("subject_id") or "")
            rating = safe_int(row.get("rating"))
            if user and subject_id in movies and rating and 1 <= rating <= 5:
                ratings.append((user, subject_id, float(rating)))
        return Dataset(movies=movies, ratings=ratings, stats=stats, source="hive")
    except Exception as exc:
        logger.warning("load hive failed: %s", exc)
        return None


def load_from_mysql() -> Dataset:
    movies: dict[str, dict[str, Any]] = {}
    try:
        rows = mysql.query(
            """
            SELECT subject_id,title,original_title,year,genres,directors,actors,countries,
                   languages,duration_min,score AS douban_score,rating_count AS score_count,
                   cover_url,detail_url,intro
            FROM movie_snapshot
            """
        )
        for row in rows:
            movie = _normalize_movie(row)
            if movie["subject_id"]:
                movies[movie["subject_id"]] = movie
    except Exception as exc:
        logger.warning("load mysql movies failed: %s", exc)

    ratings: list[tuple[str, str, float]] = []
    try:
        rows = mysql.query(
            """
            SELECT user_id, subject_id, value
            FROM app_behavior
            WHERE action='rate' AND value BETWEEN 1 AND 5
            """
        )
        for row in rows:
            user = str(row.get("user_id") or "")
            subject_id = str(row.get("subject_id") or "")
            if user and subject_id in movies:
                ratings.append((user, subject_id, float(row["value"])))
    except Exception as exc:
        logger.warning("load mysql ratings failed: %s", exc)

    stats = _stats_from_ratings(ratings)
    for subject_id, movie in movies.items():
        stat = stats.get(subject_id)
        if stat:
            movie["rating"] = stat["avg_rating"]
            movie["rating_count"] = int(stat["rating_cnt"])
    return Dataset(movies=movies, ratings=ratings, stats=stats, source="mysql")


def load_extra_users() -> list[str]:
    try:
        rows = mysql.query("SELECT user_id FROM app_user")
        return [str(row["user_id"]) for row in rows if row.get("user_id")]
    except Exception:
        return []


def load_dataset(prefer_hive: bool = True) -> Dataset:
    dataset: Dataset | None = None
    if prefer_hive:
        dataset = load_from_hive()
    if dataset is None or not dataset.movies:
        dataset = load_from_mysql()
    if dataset.movies:
        # 补齐统计：Hive 统计缺失时按评分现算
        if not dataset.stats:
            dataset.stats = _stats_from_ratings(dataset.ratings)
        for subject_id, movie in dataset.movies.items():
            stat = dataset.stats.get(subject_id)
            if stat:
                movie["rating"] = stat.get("avg_rating") or movie.get("rating")
                movie["rating_count"] = int(stat.get("rating_cnt") or 0)
    users = sorted({user for user, _, _ in dataset.ratings})
    if not users:
        users = sorted(set(load_extra_users()))
    dataset.users = users
    return dataset


def build_matrix(
    dataset: Dataset,
    extra_users: list[str] | None = None,
) -> tuple[csr_matrix, list[str], list[str], dict[str, int], dict[str, int]]:
    item_ids = dataset.item_ids
    user_ids = sorted(set(dataset.users) | set(extra_users or []))
    user_index = {user: idx for idx, user in enumerate(user_ids)}
    item_index = {item: idx for idx, item in enumerate(item_ids)}

    dedup: dict[tuple[int, int], float] = {}
    for user, subject_id, rating in dataset.ratings:
        uidx = user_index.get(user)
        iidx = item_index.get(subject_id)
        if uidx is None or iidx is None:
            continue
        dedup[(uidx, iidx)] = float(rating)

    rows = np.fromiter((key[0] for key in dedup), dtype=np.int32, count=len(dedup))
    cols = np.fromiter((key[1] for key in dedup), dtype=np.int32, count=len(dedup))
    data = np.fromiter(dedup.values(), dtype=np.float32, count=len(dedup))
    matrix = csr_matrix((data, (rows, cols)), shape=(len(user_ids), len(item_ids)), dtype=np.float32)
    matrix.sum_duplicates()
    return matrix, user_ids, item_ids, user_index, item_index


def build_content_tokens(dataset: Dataset) -> list[str]:
    tokens: list[str] = []
    for subject_id in dataset.item_ids:
        movie = dataset.movies[subject_id]
        parts = [f"g:{genre}" for genre in movie.get("genres", [])]
        parts += [f"d:{director}" for director in movie.get("directors", [])[:3]]
        parts += [f"a:{actor}" for actor in movie.get("actors", [])[:5]]
        tokens.append(" ".join(parts))
    return tokens


def hot_scores(dataset: Dataset) -> np.ndarray:
    item_ids = dataset.item_ids
    m = float(cfg("rec.bayes_m", 500))
    c = float(cfg("rec.bayes_c", 6.9))
    scores = np.zeros(len(item_ids), dtype=np.float32)
    for idx, subject_id in enumerate(item_ids):
        movie = dataset.movies[subject_id]
        stat = dataset.stats.get(subject_id, {})
        count = float(stat.get("rating_cnt") or movie.get("rating_count") or 0)
        avg10 = float(stat.get("avg_rating") or movie.get("rating") or 0.0)
        if count <= 0:
            scores[idx] = 0.0
            continue
        scores[idx] = (count / (count + m)) * avg10 + (m / (count + m)) * c
    return scores
