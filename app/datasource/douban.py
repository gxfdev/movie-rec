"""豆瓣移动端公开接口数据源（**无需任何 API Key**）。

数据来自豆瓣移动版 Web（m.douban.com）自身调用的公开端点，无需注册、无需密钥：

    GET /rexxar/api/v2/subject_collection/{name}/items   榜单（Top250 / 正在热映 / 热门 / 口碑榜）
    GET /rexxar/api/v2/movie/{id}                        影片详情（片名/年份/类型/国家/导演/演员/评分）
    GET /rexxar/api/v2/movie/{id}/interests              用户短评（含真实星级，用于协同过滤）

产出字段严格对齐 ``common/schema.py`` 的 ``MOVIE_FIELDS`` / ``CREDIT_FIELDS`` / ``RATING_FIELDS``，
与 TMDB / MovieLens / 网页爬虫三条链路完全同构，下游 ETL / 推荐 / API 无需任何改动。

为什么不用 movie.douban.com 的 HTML 页面：
    桌面版详情页现在会返回 JS 挑战页（"载入中..." + sha512 校验），requests 拿到的是 2.9KB
    空壳，解析必然失败。移动端 rexxar 接口直接返回 JSON，既稳定又省流量，且限速友好。
"""

from __future__ import annotations

import hashlib
import random
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

import requests

from common.config import cfg, env, env_float, env_int, state_dir
from common.logging import get_logger
from common.security import hash_user_identifier
from common.text import clean_text, join_multi, parse_duration, parse_year, safe_float, safe_int, truncate

logger = get_logger("datasource.douban", component="crawler")

BASE = "https://m.douban.com/rexxar/api/v2"
DEFAULT_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1"
)

# 默认采集的榜单。顺序即优先级：Top250 是长尾稳定库，热映/热门保证"实时更新"。
DEFAULT_COLLECTIONS = ("movie_top250", "movie_showing", "movie_hot_gaia", "movie_weekly_best")
COLLECTION_LABELS = {
    "movie_top250": "豆瓣 Top250",
    "movie_showing": "正在热映",
    "movie_soon": "即将上映",
    "movie_hot_gaia": "热门电影",
    "movie_weekly_best": "一周口碑榜",
    "movie_real_time_hotest": "实时热门",
}


class DoubanError(RuntimeError):
    pass


class DoubanRateLimited(DoubanError):
    """IP 级限流（接口返回 code 1309 / msg subject_ip_rate_limit）。

    注意：这是**按出口 IP** 计的限制，不是按请求。一旦触发，同一 IP 上
    换 UA、换 Referer、加匿名 Cookie 都无效，只能等（通常 10~60 分钟）
    或降低 DOUBAN_QPS。要立刻解除，可填 DOUBAN_COOKIE（自己浏览器登录后的
    Cookie，属可选，不是 API Key）。
    """


class RateLimiter:
    """自适应限速：失败就放慢，成功后逐步回到基准速度。

    实测结论（2026-11 于 3 个出口 IP）：rexxar 接口在请求过快时不返回 429，
    而是返回 **HTTP 400**。因此 400 必须当作限流信号处理——退避重试并降低速率，
    否则会被误判成"接口不存在"而大量丢数据。
    """

    def __init__(self, qps: float, jitter: float, max_interval: float = 60.0) -> None:
        self.base_interval = 1.0 / max(qps, 0.01)
        self.interval = self.base_interval
        self.jitter = max(0.0, jitter)
        self.max_interval = max_interval
        self.last = 0.0
        self.penalties = 0

    def wait(self) -> None:
        now = time.monotonic()
        delay = self.interval + (random.random() * self.jitter if self.jitter else 0.0)
        if now - self.last < delay:
            time.sleep(delay - (now - self.last))
        self.last = time.monotonic()

    def penalize(self) -> None:
        """被限流：间隔翻倍（上限 max_interval）。"""
        self.penalties += 1
        self.interval = min(self.max_interval, self.interval * 2)

    def reward(self) -> None:
        """请求成功：缓慢回落，避免长期滞留低速。"""
        if self.interval > self.base_interval:
            self.interval = max(self.base_interval, self.interval * 0.85)

    @property
    def effective_qps(self) -> float:
        return 1.0 / self.interval


@dataclass
class DoubanClient:
    """rexxar 公开接口客户端。只需 UA 与 Referer，不需要 token。

    ``DOUBAN_COOKIE`` 是**可选**的：填自己浏览器里 m.douban.com 的 Cookie
    可以显著提高限额；不填也完全可用，只是限额更低。这不是 API Key。
    """

    user_agent: str = field(default_factory=lambda: env("DOUBAN_USER_AGENT", DEFAULT_UA) or DEFAULT_UA)
    cookie: str = field(default_factory=lambda: env("DOUBAN_COOKIE", "") or "")
    timeout: int = 20
    max_retry: int = 3
    _session: requests.Session = field(init=False, repr=False)
    _limiter: RateLimiter = field(init=False, repr=False)

    def __post_init__(self) -> None:
        qps = env_float("DOUBAN_QPS", float(cfg("datasource.douban.qps", 0.5)))
        jitter = env_float("DOUBAN_JITTER", float(cfg("datasource.douban.jitter_seconds", 0.8)))
        self._session = requests.Session()
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/json",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": "https://m.douban.com/movie/",
        }
        if self.cookie.strip():
            headers["Cookie"] = self.cookie.strip()
        self._session.headers.update(headers)
        self._limiter = RateLimiter(qps, jitter)
        logger.info(
            "豆瓣客户端就绪：base=%.2f req/s，cookie=%s",
            qps, "已配置（限额更高）" if self.cookie.strip() else "未配置（匿名限额较低）",
        )

    # ---------------- 基础请求 ----------------
    # rexxar 在限流时返回 400，需要重试；其余 4xx 属于真实错误，直接放弃
    RETRY_STATUS = {400, 403, 418, 429, 500, 502, 503, 504}

    def _get(self, path: str, params: dict[str, Any] | None = None, referer: str | None = None) -> dict[str, Any]:
        url = f"{BASE}/{path.lstrip('/')}"
        headers = {"Referer": referer} if referer else {}
        last = ""
        for attempt in range(self.max_retry + 1):
            self._limiter.wait()
            try:
                response = self._session.get(url, params=params, headers=headers, timeout=self.timeout)
            except requests.RequestException as exc:
                last = f"{type(exc).__name__}: {exc}"
                self._limiter.penalize()
                time.sleep(min(60, 2 ** (attempt + 1)))
                continue

            if response.status_code == 200:
                try:
                    payload = response.json()
                except ValueError:
                    last = "响应不是合法 JSON（可能被风控）"
                    self._limiter.penalize()
                    time.sleep(min(60, 2 ** (attempt + 1)))
                    continue
                self._limiter.reward()
                return payload

            last = f"HTTP {response.status_code}"
            if response.status_code == 400 and self._is_rate_limited(response):
                # IP 级限流：再多试也没用，交给上层决定等待或降级
                raise DoubanRateLimited(
                    "豆瓣 IP 限流（code 1309 subject_ip_rate_limit）。"
                    "换 UA/Cookie 均无效，需等 10~60 分钟或降低 DOUBAN_QPS；"
                    "也可配置 DOUBAN_COOKIE 提高限额。"
                )
            if response.status_code in self.RETRY_STATUS:
                # 400 即限流：指数退避 + 主动降速，再试
                self._limiter.penalize()
                wait = min(60, 2 ** (attempt + 2))
                logger.warning(
                    "%s 返回 %s（限流），降速至 %.2f req/s，等待 %ss 后重试 %s/%s",
                    path, response.status_code, self._limiter.effective_qps, wait, attempt + 1, self.max_retry,
                )
                time.sleep(wait)
                continue
            break
        raise DoubanError(f"{url} 请求失败：{last}")

    @staticmethod
    def _is_rate_limited(response: requests.Response) -> bool:
        try:
            payload = response.json()
        except ValueError:
            return False
        return str(payload.get("code")) == "1309" or payload.get("msg") == "subject_ip_rate_limit"

    def ping(self) -> dict[str, Any]:
        """连通性自检，顺带验证接口可用。"""
        return self._get("movie/1292052", referer="https://m.douban.com/movie/subject/1292052/")

    # ---------------- 榜单发现 ----------------
    def collection_items(self, name: str, start: int = 0, count: int = 50) -> dict[str, Any]:
        return self._get(
            f"subject_collection/{name}/items",
            params={"start": start, "count": min(count, 50)},
            referer=f"https://m.douban.com/movie/subject_collection/{name}/",
        )

    def iter_collection_ids(
        self,
        collections: tuple[str, ...] | list[str],
        limit: int = 0,
        exclude: set[str] | None = None,
    ) -> list[str]:
        """从榜单里收集 subject_id，去重保序。

        ``exclude`` 是已采过的集合（增量轮换用），命中就跳过并且**不占用 limit**，
        这样每天抓的是新片，片库逐日累积。凑够 ``limit`` 个立即返回，避免多翻页
        浪费配额——匿名 IP 的配额很紧。
        """
        exclude = exclude or set()
        ids: list[str] = []
        seen: set[str] = set()
        for name in collections:
            label = COLLECTION_LABELS.get(name, name)
            start = 0
            before = len(ids)
            while True:
                try:
                    payload = self.collection_items(name, start=start, count=50)
                except DoubanRateLimited:
                    raise  # 限流交给上层：等待或降级
                except DoubanError as exc:
                    logger.warning("榜单 %s 拉取失败，跳过：%s", label, exc)
                    break
                items = payload.get("subject_collection_items") or []
                if not items:
                    break
                for item in items:
                    subject_id = str(item.get("id") or "").strip()
                    if not subject_id or subject_id in seen or subject_id in exclude:
                        continue
                    # 只要电影，跳过剧集 / 综艺
                    if item.get("type") and item.get("type") != "movie":
                        continue
                    seen.add(subject_id)
                    ids.append(subject_id)
                    if limit and len(ids) >= limit:
                        logger.info("榜单 %s 新增 %s 部（累计 %s，够用即停）", label, len(ids) - before, len(ids))
                        return ids
                total = safe_int(payload.get("total"), 0) or 0
                start += len(items)
                if start >= total or len(items) < 50:
                    break
            logger.info("榜单 %s 新增 %s 部（累计 %s）", label, len(ids) - before, len(ids))
        return ids

    # ---------------- 详情 / 短评 ----------------
    def subject(self, subject_id: str) -> dict[str, Any]:
        return self._get(
            f"movie/{subject_id}",
            referer=f"https://m.douban.com/movie/subject/{subject_id}/",
        )

    def interests(self, subject_id: str, start: int = 0, count: int = 50, order_by: str = "hot") -> dict[str, Any]:
        return self._get(
            f"movie/{subject_id}/interests",
            params={"start": start, "count": min(count, 50), "order_by": order_by},
            referer=f"https://m.douban.com/movie/subject/{subject_id}/",
        )

    def iter_interests(self, subject_id: str, pages: int = 2) -> Iterator[dict[str, Any]]:
        for page in range(max(1, pages)):
            try:
                payload = self.interests(subject_id, start=page * 50, count=50)
            except DoubanRateLimited:
                raise  # 限流上抛，由 sync 决定等待或降级
            except DoubanError as exc:
                logger.warning("短评 %s 第 %s 页失败：%s", subject_id, page + 1, exc)
                return
            items = payload.get("interests") or []
            if not items:
                return
            for item in items:
                yield item
            total = safe_int(payload.get("total"), 0) or 0
            if (page + 1) * 50 >= total:
                return


# ---------------- 字段映射 ----------------
def _person_id(name: str) -> str:
    """rexxar 不返回影人 ID，用姓名哈希做稳定主键（跨次采集一致）。"""
    return hashlib.sha1(clean_text(name).encode("utf-8")).hexdigest()[:16]


def _release_date(pubdate: Any, expected_year: int | None) -> str:
    """从 pubdate 取上映日期。

    pubdate 是**中国大陆**上映日期，形如 ['1998-04-03(中国大陆)']。
    老片重映时，接口只返回重映场次（例如《肖申克的救赎》1994 年的片子只给了
    '2026-08-28(中国大陆)'），直接拿来当上映日期会严重偏差。因此要求与
    ``year`` 字段相差不超过 1 年，否则宁可留空——年份本身仍有独立字段。
    """
    if not isinstance(pubdate, list) or not pubdate:
        return ""
    found: list[str] = []
    for raw in pubdate:
        text = clean_text(raw)
        digits = ""
        for ch in text:
            if ch.isdigit() or ch == "-":
                digits += ch
            elif digits:
                break
        parts = digits.split("-")
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            found.append(f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}")
    if not found:
        return ""
    valid = sorted(d for d in found if d > "1900-01-01")
    if not valid:
        return ""
    if expected_year:
        matched = [d for d in valid if abs(int(d[:4]) - expected_year) <= 1]
        return matched[0] if matched else ""
    return valid[0]


def _duration_min(payload: dict[str, Any]) -> int | None:
    durations = payload.get("durations") or []
    if isinstance(durations, list):
        for raw in durations:
            value = parse_duration(raw)
            if value:
                return value
    return parse_duration(payload.get("duration") or "")


def to_ods_rows(payload: dict[str, Any], crawl_time: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """把 rexxar 影片详情映射成 (movie_row, credit_rows)。"""
    subject_id = str(payload.get("id") or "").strip()
    title = clean_text(payload.get("title"))
    if not subject_id or not title:
        raise DoubanError("详情缺少 id 或 title")

    rating = payload.get("rating") or {}
    score = safe_float(rating.get("value"))
    score_count = safe_int(rating.get("count"), 0) or 0
    details = rating.get("details") or {}
    star_dist = ""
    if isinstance(details, dict) and details:
        parts = []
        for star in ("5", "4", "3", "2", "1"):
            value = details.get(star)
            if value is not None:
                parts.append(f"{star}:{value}")
        star_dist = ",".join(parts)

    release_year = parse_year(str(payload.get("year") or "")) or parse_year(str(payload.get("pubdate") or ""))
    release_date = _release_date(payload.get("pubdate"), release_year)

    directors = [clean_text(item.get("name")) for item in (payload.get("directors") or []) if item.get("name")]
    actors = [clean_text(item.get("name")) for item in (payload.get("actors") or []) if item.get("name")]

    movie = {
        "subject_id": subject_id,
        "title": title,
        "original_title": clean_text(payload.get("original_title")) or title,
        "release_year": release_year,
        "release_date": release_date,
        "countries": join_multi(payload.get("countries") or []),
        "genres": join_multi(payload.get("genres") or []),
        "languages": join_multi(payload.get("languages") or []),
        "duration_min": _duration_min(payload),
        "directors": join_multi(directors),
        # rexxar 不单列编剧，保留空列以维持列序
        "screenwriters": "",
        "actors": join_multi(actors[:20]),
        "aka": join_multi(payload.get("aka") or []),
        # rexxar 不返回 IMDb ID，保留空列
        "imdb_id": "",
        "douban_score": score,
        "score_count": score_count,
        "star_dist": star_dist,
        "intro": truncate(payload.get("intro") or "", 2000),
        "cover_url": clean_text(payload.get("cover_url") or payload.get("pic") or ""),
        "detail_url": clean_text(payload.get("url") or f"https://movie.douban.com/subject/{subject_id}/"),
        "crawl_time": crawl_time,
    }

    credits: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for order, name in enumerate(directors):
        person_id = _person_id(name)
        if (person_id, "director") in seen:
            continue
        seen.add((person_id, "director"))
        credits.append(
            {
                "subject_id": subject_id,
                "person_id": person_id,
                "person_name": name,
                "credit_type": "director",
                "role_name": "",
                "order_no": order,
                "crawl_time": crawl_time,
            }
        )
    for order, name in enumerate(actors[:20]):
        person_id = _person_id(name)
        if (person_id, "actor") in seen:
            continue
        seen.add((person_id, "actor"))
        credits.append(
            {
                "subject_id": subject_id,
                "person_id": person_id,
                "person_name": name,
                "credit_type": "actor",
                "role_name": "",
                "order_no": order,
                "crawl_time": crawl_time,
            }
        )
    return movie, credits


def interests_to_ratings(items: list[dict[str, Any]], subject_id: str, crawl_time: str) -> list[dict[str, Any]]:
    """短评 → user_rating 行。星级取 rating.value（1~5），用户 ID 哈希后入库。"""
    rows: list[dict[str, Any]] = []
    for item in items:
        rating = item.get("rating") or {}
        value = safe_int(rating.get("value"), 0) or 0
        if value <= 0:
            continue
        user = item.get("user") or {}
        raw_user = str(user.get("id") or user.get("uid") or "").strip()
        if not raw_user:
            continue
        rows.append(
            {
                "user_hash": hash_user_identifier(raw_user),
                "subject_id": subject_id,
                "rating": min(5, max(1, value)),
                "useful_count": safe_int(item.get("vote_count"), 0) or 0,
                "comment_time": clean_text(item.get("create_time")),
                "comment_digest": truncate(item.get("comment") or "", 100),
                "crawl_time": crawl_time,
            }
        )
    return rows


def collections_from_config() -> tuple[str, ...]:
    raw = env("DOUBAN_COLLECTIONS", "") or ""
    if raw.strip():
        return tuple(part.strip() for part in raw.split(",") if part.strip())
    configured = cfg("datasource.douban.collections", None)
    if isinstance(configured, list) and configured:
        return tuple(str(item) for item in configured)
    return DEFAULT_COLLECTIONS


# ---------------- 增量状态 ----------------
# 匿名配额有限，每天只抓几十部。用本地状态文件记录已入库的影片，
# 下次从榜单里跳过它们，片库才能逐日累积，而不是每天重复抓同样前 N 部。
def seen_file() -> Path:
    return Path(state_dir()) / "douban_seen.txt"


def load_seen() -> set[str]:
    path = seen_file()
    if not path.exists():
        return set()
    return {line.strip() for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()}


def reset_seen() -> None:
    """榜单全部采完后重置，下一轮开始刷新已有影片的评分与热度。"""
    seen_file().unlink(missing_ok=True)


def mark_seen(subject_ids: list[str]) -> None:
    if not subject_ids:
        return
    path = seen_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = load_seen()
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        for subject_id in subject_ids:
            if subject_id not in existing:
                fh.write(subject_id + "\n")


def interest_pages() -> int:
    return env_int("DOUBAN_INTEREST_PAGES", int(cfg("datasource.douban.interest_pages", 2)))


def now_text() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
