"""MovieLens 真实评分数据集（GroupLens 官方发布）。

用途：提供真实的"用户-影片-评分"矩阵，这是协同过滤唯一可靠的输入。
      站点页面无法合法批量获取逐用户评分，公开数据集是正解。

数据来源：https://grouplens.org/datasets/movielens/
- ml-latest-small：610 用户 / 9.7k 影片 / 10 万评分（约 1 MB，默认）
- ml-25m：16.2 万用户 / 6.2 万影片 / 2500 万评分（约 250 MB，可选）

许可：GroupLens 研究用途许可，仅限学习/研究，不得商用或再分发。
     使用前请阅读数据集内 README.html。

与 TMDB 的连接键：links.csv 的 tmdbId 即 ODS 的 subject_id，
因此两路数据可以自然合并，无需人工对齐。
"""

from __future__ import annotations

import csv
import re
import urllib.request
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from common.config import cfg, env
from common.logging import get_logger
from common.security import hash_user_identifier
from common.text import join_multi, safe_float, safe_int

logger = get_logger("datasource.movielens", component="crawler")

ML_SMALL_URL = "https://files.grouplens.org/datasets/movielens/ml-latest-small.zip"
ML_25M_URL = "https://files.grouplens.org/datasets/movielens/ml-25m.zip"
DEFAULT_URL = str(env("MOVIELENS_URL", str(cfg("datasource.movielens.url", ML_SMALL_URL))) or ML_SMALL_URL)

YEAR_RE = re.compile(r"\((\d{4})\)\s*$")


class MovieLensError(RuntimeError):
    pass


@dataclass
class MovieLensStats:
    movies: int = 0
    ratings: int = 0
    users: int = 0


def _download(url: str, dest: Path, timeout: int = 300) -> None:
    """下载数据集。

    两个兼容处理：
    1. 优先用 requests（自带 certifi 根证书，避免 Windows/macOS 上的
       `CERTIFICATE_VERIFY_FAILED`）。
    2. 若走了系统代理但代理连不上（企业网/CI 常见），自动绕开代理重试一次。
    """
    headers = {"User-Agent": "MovieRec/1.0 (+https://grouplens.org/datasets/movielens/)"}
    try:
        import requests
    except ImportError:  # pragma: no cover
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=timeout) as response, dest.open("wb") as fh:
            while chunk := response.read(1 << 20):
                fh.write(chunk)
        return

    def _stream(session: Any) -> None:
        with session.get(url, headers=headers, timeout=timeout, stream=True) as response:
            response.raise_for_status()
            with dest.open("wb") as fh:
                for chunk in response.iter_content(chunk_size=1 << 20):
                    if chunk:
                        fh.write(chunk)

    session = requests.Session()
    try:
        _stream(session)
    except (requests.exceptions.ProxyError, requests.exceptions.SSLError) as exc:
        logger.warning("直连失败（%s: %s），尝试绕开系统代理重试", type(exc).__name__, exc)
        session.close()
        session = requests.Session()
        session.trust_env = False  # 忽略 HTTP_PROXY / HTTPS_PROXY
        _stream(session)
    finally:
        session.close()


def ensure_dataset(target: str | Path, url: str | None = None, force: bool = False) -> Path:
    """确保本地有可用的数据集目录，返回包含 movies.csv 的目录。"""
    target = Path(target)
    if target.is_file() and target.suffix == ".zip":
        extract_dir = target.with_suffix("")
        if force or not (extract_dir / "movies.csv").exists():
            with zipfile.ZipFile(target) as zf:
                zf.extractall(extract_dir)
        return extract_dir

    if (target / "movies.csv").exists() and not force:
        return target

    url = url or DEFAULT_URL
    target.mkdir(parents=True, exist_ok=True)
    archive = target / "movielens.zip"
    logger.info("下载 MovieLens 数据集 %s -> %s", url, archive)
    _download(url, archive)
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(target)
    # 官方 zip 内层有一级目录，兼容两种布局
    if (target / "movies.csv").exists():
        return target
    for child in target.iterdir():
        if child.is_dir() and (child / "movies.csv").exists():
            return child
    raise MovieLensError(f"{target} 中未找到 movies.csv，请检查数据集是否完整")


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        raise MovieLensError(f"缺少文件：{path}")
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def load(
    dataset_dir: str | Path,
    dt: str,
    min_ratings: int = 20,
    min_user_ratings: int | None = None,
    crawl_time: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], MovieLensStats]:
    """返回 (movie 行, credit 行, rating 行, 统计)。

    min_ratings：只保留评分数达标的影片，避免长尾噪声主导内容相似度；
    min_user_ratings：丢弃评分过少的用户，提升协同过滤质量。
    """
    directory = Path(dataset_dir)
    if min_user_ratings is None:
        min_user_ratings = int(cfg("datasource.movielens.min_user_ratings", 5))
    crawl_time = crawl_time or datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")

    # links.csv: movieId -> (tmdbId, imdbId)，是与 TMDB 数据集对齐的唯一桥梁
    links: dict[str, tuple[str, str]] = {}
    for row in _read_csv(directory / "links.csv"):
        movie_id = (row.get("movieId") or "").strip()
        if not movie_id:
            continue
        tmdb_id = (row.get("tmdbId") or "").strip()
        imdb_id = (row.get("imdbId") or "").strip()
        imdb_id = f"tt{int(imdb_id):07d}" if imdb_id.isdigit() else ""
        links[movie_id] = (tmdb_id, imdb_id)

    # 1) 聚合评分：影片维度 + 用户维度
    per_movie: dict[str, list[float]] = defaultdict(list)
    per_user: dict[str, list[str]] = defaultdict(list)
    raw_ratings: list[tuple[str, str, float, str]] = []
    for row in _read_csv(directory / "ratings.csv"):
        movie_id = (row.get("movieId") or "").strip()
        user_id = (row.get("userId") or "").strip()
        value = safe_float(row.get("rating"), None)
        if not movie_id or not user_id or value is None:
            continue
        timestamp = safe_int(row.get("timestamp"), 0) or 0
        when = datetime.fromtimestamp(timestamp).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        raw_ratings.append((user_id, movie_id, value, when))
        per_movie[movie_id].append(value)
        per_user[user_id].append(movie_id)

    keep_users = {uid for uid, movies in per_user.items() if len(movies) >= min_user_ratings}
    keep_movies = {mid for mid, values in per_movie.items() if len(values) >= min_ratings}

    # 2) 影片维度
    movies: list[dict[str, Any]] = []
    for row in _read_csv(directory / "movies.csv"):
        movie_id = (row.get("movieId") or "").strip()
        if movie_id not in keep_movies:
            continue
        raw_title = (row.get("title") or "").strip()
        match = YEAR_RE.search(raw_title)
        year = int(match.group(1)) if match else 0
        title = YEAR_RE.sub("", raw_title).strip()
        genres = [g for g in (row.get("genres") or "").split("|") if g and g != "(no genres listed)"]
        values = per_movie[movie_id]
        count = len(values)
        mean = sum(values) / count
        dist = defaultdict(int)
        for value in values:
            dist[max(1, min(5, int(round(value))))] += 1
        star_dist = ",".join(f"{star}:{dist[star] * 100.0 / count:.1f}" for star in range(5, 0, -1))

        tmdb_id, imdb_id = links.get(movie_id, ("", ""))
        movies.append(
            {
                "subject_id": tmdb_id or f"ml{movie_id}",
                "title": title,
                "original_title": title,
                "release_year": year,
                "release_date": f"{year}-01-01" if year else "",
                "countries": "",
                "genres": join_multi(genres),
                "languages": "",
                "duration_min": 0,
                "directors": "",
                "screenwriters": "",
                "actors": "",
                "aka": "",
                "imdb_id": imdb_id,
                "douban_score": round(mean * 2, 1),
                "score_count": count,
                "star_dist": star_dist,
                "intro": "",
                "cover_url": "",
                "detail_url": f"https://movielens.org/movies/{movie_id}",
                "crawl_time": crawl_time,
            }
        )

    subject_of = {row["subject_id"] for row in movies}
    movie_to_subject = {
        mid: (links.get(mid, ("", ""))[0] or f"ml{mid}") for mid in keep_movies
    }

    # 3) 评分行：0.5 星精度四舍五入到 1-5 星，保持 ODS 的 INT 契约
    ratings: list[dict[str, Any]] = []
    for user_id, movie_id, value, when in raw_ratings:
        if user_id not in keep_users or movie_id not in keep_movies:
            continue
        star = max(1, min(5, int(round(value))))
        ratings.append(
            {
                "user_hash": hash_user_identifier(f"ml:{user_id}"),
                "subject_id": movie_to_subject[movie_id],
                "rating": star,
                "useful_count": 0,
                "comment_time": when,
                "comment_digest": "",
                "crawl_time": crawl_time,
            }
        )

    stats = MovieLensStats(movies=len(subject_of), ratings=len(ratings), users=len(keep_users))
    logger.info(
        "MovieLens 载入完成 movies=%s ratings=%s users=%s",
        stats.movies,
        stats.ratings,
        stats.users,
    )
    return movies, [], ratings, stats
