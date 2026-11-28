"""TMDB 官方 API 数据源（真实数据，需自备 API Key）。

为什么选 TMDB：
- 官方公开 REST API，有明确使用条款，不需要抓页面、不触发反爬；
- 提供 trending / now_playing 等"实时榜单"，天然满足增量与实时更新；
- 提供 credits（导演/编剧/演员）、external_ids（IMDb）、海报与多语言简介，
  这些正是内容召回与前端展示需要的字段。

申请 Key：https://www.themoviedb.org/settings/api  （免费，注册即可）
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Iterator

import requests

from common.config import cfg, env
from common.logging import get_logger
from common.text import join_multi, safe_float, safe_int, truncate

logger = get_logger("datasource.tmdb", component="crawler")

API_BASE = "https://api.themoviedb.org/3"
IMAGE_BASE = "https://image.tmdb.org/t/p/w500"
SITE_BASE = "https://www.themoviedb.org/movie"


class TMDBError(RuntimeError):
    """TMDB 调用失败（鉴权、限流、网络或返回体异常）。"""


@dataclass
class TMDBClient:
    api_key: str = field(default_factory=lambda: env("TMDB_API_KEY", "") or "")
    language: str = field(
        default_factory=lambda: env("TMDB_LANGUAGE", str(cfg("datasource.tmdb.language", "zh-CN"))) or "zh-CN"
    )
    region: str = field(
        default_factory=lambda: env("TMDB_REGION", str(cfg("datasource.tmdb.region", "CN"))) or "CN"
    )
    timeout: int = 20
    retries: int = 3
    min_interval: float = 0.06  # 约 16 req/s，远低于官方限流

    def __post_init__(self) -> None:
        if not self.api_key:
            raise TMDBError(
                "未配置 TMDB_API_KEY。请在 .env 中填写，或改用 --source movielens 走 MovieLens 真实数据集。"
            )
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json"})
        self._last_call = 0.0
        # v4 Read Access Token 以 eyJ 开头，用 Bearer；v3 用 api_key 查询参数
        self._bearer = self.api_key.startswith("eyJ")

    # ---------------- 基础请求 ----------------
    def _throttle(self) -> None:
        delta = time.time() - self._last_call
        if delta < self.min_interval:
            time.sleep(self.min_interval - delta)
        self._last_call = time.time()

    def _get(self, path: str, **params: Any) -> dict[str, Any]:
        params.setdefault("language", self.language)
        url = f"{API_BASE}{path}"
        headers: dict[str, str] = {}
        if self._bearer:
            headers["Authorization"] = f"Bearer {self.api_key}"
        else:
            params["api_key"] = self.api_key

        last_error = ""
        for attempt in range(self.retries + 1):
            self._throttle()
            try:
                response = self.session.get(url, params=params, headers=headers, timeout=self.timeout)
            except requests.RequestException as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                time.sleep(min(30, 2 ** (attempt + 1)))
                continue

            if response.status_code == 200:
                return response.json()
            if response.status_code == 401:
                raise TMDBError("TMDB 鉴权失败（401）：请检查 TMDB_API_KEY 是否有效")
            if response.status_code == 404:
                raise TMDBError(f"TMDB 资源不存在（404）：{path}")
            if response.status_code == 429:
                retry_after = int(response.headers.get("Retry-After", "5"))
                logger.warning("TMDB 限流，等待 %ss", retry_after)
                time.sleep(retry_after)
                continue
            last_error = f"HTTP {response.status_code}: {response.text[:200]}"
            time.sleep(min(30, 2 ** (attempt + 1)))

        raise TMDBError(f"TMDB 请求失败 {path}: {last_error}")

    def ping(self) -> bool:
        self._get("/configuration")
        return True

    # ---------------- 榜单（增量/实时更新的入口） ----------------
    def _paged(self, path: str, pages: int, **params: Any) -> Iterator[dict[str, Any]]:
        for page in range(1, max(1, pages) + 1):
            payload = self._get(path, page=page, **params)
            results = payload.get("results") or []
            if not results:
                break
            for item in results:
                yield item
            if page >= int(payload.get("total_pages", 1)):
                break

    def trending(self, window: str = "day", pages: int = 1) -> Iterator[dict[str, Any]]:
        return self._paged(f"/trending/movie/{window}", pages)

    def popular(self, pages: int = 1) -> Iterator[dict[str, Any]]:
        return self._paged("/movie/popular", pages, region=self.region)

    def top_rated(self, pages: int = 1) -> Iterator[dict[str, Any]]:
        return self._paged("/movie/top_rated", pages, region=self.region)

    def now_playing(self, pages: int = 1) -> Iterator[dict[str, Any]]:
        return self._paged("/movie/now_playing", pages, region=self.region)

    def discover(self, pages: int = 1, **filters: Any) -> Iterator[dict[str, Any]]:
        filters.setdefault("sort_by", "vote_count.desc")
        filters.setdefault("vote_count.gte", 200)
        return self._paged("/discover/movie", pages, **filters)

    def movie(self, movie_id: int | str) -> dict[str, Any]:
        return self._get(
            f"/movie/{movie_id}",
            append_to_response="credits,external_ids",
        )


# ---------------- 映射为 ODS 行 ----------------
def _crew_names(credits: dict[str, Any], jobs: set[str]) -> list[str]:
    names = [
        person.get("name", "")
        for person in credits.get("crew", [])
        if (person.get("job") or "") in jobs
    ]
    return list(dict.fromkeys(name for name in names if name))


def to_ods_rows(payload: dict[str, Any], crawl_time: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """TMDB movie detail -> (movie 行, credit 行列表)。字段顺序由 common.schema 决定。"""
    movie_id = payload.get("id")
    if not movie_id:
        raise TMDBError("TMDB 返回体缺少 id")

    credits = payload.get("credits") or {}
    external = payload.get("external_ids") or {}
    release_date = payload.get("release_date") or ""
    vote_average = safe_float(payload.get("vote_average"), 0.0) or 0.0
    vote_count = safe_int(payload.get("vote_count"), 0) or 0
    poster = payload.get("poster_path")

    genres = [item.get("name", "") for item in payload.get("genres", []) or []]
    countries = [
        item.get("name") or item.get("iso_3166_1", "")
        for item in payload.get("production_countries", []) or []
    ]
    languages = [
        item.get("name") or item.get("iso_639_1", "")
        for item in payload.get("spoken_languages", []) or []
    ]

    cast = (credits.get("cast") or [])[:20]
    movie = {
        "subject_id": str(movie_id),
        "title": payload.get("title") or payload.get("original_title") or "",
        "original_title": payload.get("original_title") or "",
        "release_year": safe_int(release_date[:4], 0) or 0,
        "release_date": release_date,
        "countries": join_multi(countries),
        "genres": join_multi(genres),
        "languages": join_multi(languages),
        "duration_min": safe_int(payload.get("runtime"), 0) or 0,
        "directors": join_multi(_crew_names(credits, {"Director"})),
        "screenwriters": join_multi(_crew_names(credits, {"Writer", "Screenplay", "Story"})),
        "actors": join_multi([person.get("name", "") for person in cast]),
        "aka": "",
        "imdb_id": external.get("imdb_id") or "",
        # 该列语义为"数据源评分（0-10）"，TMDB 用 vote_average
        "douban_score": round(vote_average, 1) if vote_count else "",
        "score_count": vote_count,
        "star_dist": "",
        "intro": truncate(payload.get("overview") or "", 2000),
        "cover_url": f"{IMAGE_BASE}{poster}" if poster else "",
        "detail_url": f"{SITE_BASE}/{movie_id}",
        "crawl_time": crawl_time,
    }

    rows: list[dict[str, Any]] = []
    for index, name in enumerate(_crew_names(credits, {"Director"})):
        rows.append(_credit_row(movie_id, name, "director", "", index, crawl_time))
    for index, name in enumerate(_crew_names(credits, {"Writer", "Screenplay", "Story"})):
        rows.append(_credit_row(movie_id, name, "writer", "", index, crawl_time))
    for index, person in enumerate(cast):
        rows.append(
            _credit_row(
                movie_id,
                person.get("name", ""),
                "actor",
                person.get("character", "") or "",
                index,
                crawl_time,
                person_id=person.get("id"),
            )
        )
    return movie, [row for row in rows if row["person_name"]]


def _credit_row(
    movie_id: Any,
    name: str,
    credit_type: str,
    role_name: str,
    order_no: int,
    crawl_time: str,
    person_id: Any = None,
) -> dict[str, Any]:
    pid = f"tmdb{person_id}" if person_id else f"tmdb-name:{name}"
    return {
        "subject_id": str(movie_id),
        "person_id": pid,
        "person_name": name,
        "credit_type": credit_type,
        "role_name": role_name,
        "order_no": order_no,
        "crawl_time": crawl_time,
    }
