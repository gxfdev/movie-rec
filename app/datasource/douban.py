"""豆瓣移动端公开接口数据源，无需 API Key。

    GET /rexxar/api/v2/subject_collection/{name}/items   榜单（Top250 / 高分 / 经典 / 热映）
    GET /rexxar/api/v2/movie/{id}                        影片详情（片名/年份/类型/国家/导演/演员/评分）
    GET /rexxar/api/v2/movie/{id}/interests              用户短评（含真实星级，用于协同过滤）

产出字段对齐 ``common/schema.py`` 的 MOVIE_FIELDS / CREDIT_FIELDS / RATING_FIELDS，
与 TMDB / MovieLens 链路同构，下游 ETL / 推荐 / API 不需要改动。

桌面版 movie.douban.com 现在返回 JS 挑战页（"载入中..." + sha512），requests 拿到的是
2.9KB 空壳，所以这里走移动端的 rexxar JSON 接口。
"""

from __future__ import annotations

import hashlib
import random
import re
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

# 默认采集的榜单。顺序即优先级：Top250 与高分/经典两个 500 长榜撑起片库规模，
# 热映/热门/口碑榜保证每天都有新片进来。
DEFAULT_COLLECTIONS = (
    "movie_top250",
    "movie_score",
    "movie_classic",
    "movie_hot_gaia",
    "movie_showing",
    "movie_weekly_best",
    "movie_real_time_hotest",
    "movie_soon",
)
COLLECTION_LABELS = {
    "movie_top250": "豆瓣 Top250",
    "movie_score": "豆瓣高分榜",
    "movie_classic": "豆瓣经典榜",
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
    """按出口 IP 配额节流的令牌桶。

    实测（2026-11，匿名出口 IP）：60 秒窗口内前 35~37 次请求正常，第 38 次起
    返回 HTTP 400 + code 1309，之后该窗口内全部失败。所以稳态速率必须压在
    30 次/分钟以内，同时用一个小容量令牌桶允许短突发，避免每 60 秒都卡在窗口边界。
    """

    def __init__(self, qps: float, jitter: float, capacity: float = 3.0, min_rate: float = 0.15) -> None:
        self.base_rate = max(0.05, qps)
        self.rate = self.base_rate
        self.capacity = max(1.0, capacity)
        self.tokens = self.capacity
        self.jitter = max(0.0, jitter)
        self.min_rate = min_rate
        self.updated = time.monotonic()
        self.penalties = 0

    def wait(self) -> None:
        while True:
            now = time.monotonic()
            self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
            self.updated = now
            if self.tokens >= 1.0:
                self.tokens -= 1.0
                break
            time.sleep(min(2.0, (1.0 - self.tokens) / self.rate))
        if self.jitter:
            time.sleep(random.random() * self.jitter)

    def penalize(self) -> None:
        """被限流：速率打折、清空令牌，短时间内不再突发。"""
        self.penalties += 1
        self.rate = max(self.min_rate, self.rate * 0.7)
        self.tokens = 0.0
        self.updated = time.monotonic()

    def cooldown(self, seconds: float = 65.0) -> None:
        """命中 IP 限流后原地等待一个窗口，比直接抛错更适合长跑采集。"""
        self.penalize()
        time.sleep(seconds + random.random() * 10)

    def reward(self) -> None:
        """请求成功：极缓慢地回到基准速率，避免长期滞留低速。"""
        if self.rate < self.base_rate:
            self.rate = min(self.base_rate, self.rate * 1.02)

    @property
    def effective_qps(self) -> float:
        return self.rate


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
    max_cooldowns: int = 6
    cooldown_seconds: float = 65.0
    _session: requests.Session = field(init=False, repr=False)
    _limiter: RateLimiter = field(init=False, repr=False)

    def __post_init__(self) -> None:
        qps = env_float("DOUBAN_QPS", float(cfg("datasource.douban.qps", 0.3)))
        jitter = env_float("DOUBAN_JITTER", float(cfg("datasource.douban.jitter_seconds", 0.6)))
        self.max_cooldowns = env_int(
            "DOUBAN_MAX_COOLDOWNS", int(cfg("datasource.douban.max_cooldowns", self.max_cooldowns))
        )
        self.cooldown_seconds = env_float(
            "DOUBAN_COOLDOWN_SECONDS", float(cfg("datasource.douban.cooldown_seconds", self.cooldown_seconds))
        )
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
        self._blocked: set[str] = set()
        logger.info(
            "豆瓣客户端就绪：base=%.2f req/s，cookie=%s",
            qps, "已配置（限额更高）" if self.cookie.strip() else "未配置（匿名限额较低）",
        )

    # ---------------- 基础请求 ----------------
    # rexxar 在限流时返回 400，需要重试；其余 4xx 属于真实错误，直接放弃
    RETRY_STATUS = {400, 403, 418, 429, 500, 502, 503, 504}

    # 三类接口的限额**不是一回事**（2026-11 实测同一出口 IP）：
    #   榜单 items   → 正常，count=250 一次拿 250 部
    #   短评 interests → 正常
    #   详情 movie/{id} → 400 + code 1309，连续多天都是这个状态
    # 详情被单独掐死时，如果还按全局冷却 180 秒去重试 250 部，整轮就废了。
    # 所以按接口类型给冷却预算：详情 0 次（撞一次就整轮放弃），榜单 100 次。
    COOLDOWN_BUDGET = {"collection": 100, "interest": 30, "detail": 0}

    def _get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        referer: str | None = None,
        kind: str = "detail",
    ) -> dict[str, Any]:
        if kind in self._blocked:
            raise DoubanError(f"{path} 跳过：本轮 {kind} 接口已被限流")
        url = f"{BASE}/{path.lstrip('/')}"
        headers = {"Referer": referer} if referer else {}
        budget = self.COOLDOWN_BUDGET.get(kind, self.max_cooldowns)
        last = ""
        attempt = 0
        cooldowns = 0
        while attempt <= self.max_retry:
            self._limiter.wait()
            try:
                response = self._session.get(url, params=params, headers=headers, timeout=self.timeout)
            except requests.RequestException as exc:
                last = f"{type(exc).__name__}: {exc}"
                self._limiter.penalize()
                time.sleep(min(20, 2 ** (attempt + 1)))
                attempt += 1
                continue

            if response.status_code == 200:
                try:
                    payload = response.json()
                except ValueError:
                    last = "响应不是合法 JSON（可能被风控）"
                    self._limiter.penalize()
                    time.sleep(min(20, 2 ** (attempt + 1)))
                    attempt += 1
                    continue
                self._limiter.reward()
                return payload

            last = f"HTTP {response.status_code}"
            if response.status_code == 400 and self._is_rate_limited(response):
                cooldowns += 1
                if cooldowns > budget:
                    if kind != "collection":
                        # 榜单是命脉，其余接口被掐就降级跳过，别拖死整轮
                        self._blocked.add(kind)
                        raise DoubanError(f"{kind} 接口被 IP 限流（1309），本轮跳过")
                    raise DoubanRateLimited(
                        "豆瓣 IP 限流（code 1309 subject_ip_rate_limit），"
                        f"已连续冷却 {cooldowns - 1} 次仍未恢复。换 UA/Cookie 均无效，"
                        "只能换出口 IP 或等待 10~60 分钟；也可在 .env 里调低 DOUBAN_QPS。"
                    )
                wait = self.cooldown_seconds
                logger.warning(
                    "%s 触发 IP 限流，冷却 %.0fs 后继续（%s/%s），当前速率 %.2f req/s",
                    path, wait, cooldowns, budget, self._limiter.effective_qps,
                )
                self._limiter.cooldown(wait)
                continue  # 冷却后重试同一请求，不消耗重试次数
            if response.status_code in self.RETRY_STATUS:
                self._limiter.penalize()
                wait = min(20, 2 ** (attempt + 1))
                logger.warning("%s 返回 %s，%.0fs 后重试 %s/%s", path, response.status_code, wait, attempt + 1, self.max_retry)
                time.sleep(wait)
                attempt += 1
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

    @property
    def blocked_kinds(self) -> frozenset[str]:
        """本轮已被 IP 限流、不再尝试的接口类型。"""
        return frozenset(self._blocked)

    def ping(self) -> dict[str, Any]:
        """连通性自检。

        特意走榜单接口而不是详情接口：详情 ``movie/{id}`` 的限额比榜单严得多，
        用它做探活会在详情被单独限流时把整轮采集误判成"豆瓣不可用"。
        """
        return self.collection_items("movie_top250", start=0, count=1)

    # ---------------- 榜单发现 ----------------
    # 单页上限远不止 20：实测 count=250 一次就能拿回 250 条完整卡片
    # （title / cover_url / rating / card_subtitle / description 全都在）。
    # 这是本项目最省配额的一条路——匿名 IP 一个窗口只够 40 来次请求，
    # 一次请求换 250 部片，比一部一次详情快两个数量级。
    MAX_PAGE = 250

    def collection_items(self, name: str, start: int = 0, count: int = 50) -> dict[str, Any]:
        return self._get(
            f"subject_collection/{name}/items",
            params={"start": start, "count": max(1, min(count, self.MAX_PAGE))},
            referer=f"https://m.douban.com/movie/subject_collection/{name}/",
            kind="collection",
        )

    def iter_collection_cards(
        self,
        collections: tuple[str, ...] | list[str],
        limit: int = 0,
        exclude: set[str] | None = None,
        max_pages: int = 12,
    ) -> tuple[list[tuple[str, int, dict[str, Any]]], list[tuple[str, int, str]]]:
        """按榜单批量取卡片，返回 (卡片列表, 榜单归属列表)。

        卡片 ``[(榜单名, 榜内名次, 卡片原始 JSON)]`` 按影片去重保序——一部片只建
        一条影片记录；而榜单归属 ``[(榜单名, 名次, 影片ID)]`` **不去重**：同一部片
        常常同时挂在实时热门和热门电影两个榜上，名次必须各记各的，否则某一个榜
        会整榜缺席（首页主推的实时热门就吃过这个亏）。

        与 ``iter_collection_ids`` 的区别是保留卡片本身，调用方不必再逐部请求详情
        就能建出一条完整影片记录，配额消耗从「1 部 1 次」降到「250 部 1 次」。
        """
        exclude = exclude or set()
        cards: list[tuple[str, int, dict[str, Any]]] = []
        memberships: list[tuple[str, int, str]] = []
        seen: set[str] = set()
        for name in collections:
            label = COLLECTION_LABELS.get(name, name)
            start = 0
            pages = 0
            before = len(cards)
            while True:
                try:
                    payload = self.collection_items(name, start=start, count=self.MAX_PAGE)
                except DoubanRateLimited:
                    raise
                except DoubanError as exc:
                    logger.warning("榜单 %s 拉取失败，跳过：%s", label, exc)
                    break
                items = payload.get("subject_collection_items") or []
                if not items:
                    break
                for offset, item in enumerate(items):
                    subject_id = str(item.get("id") or "").strip()
                    if not subject_id:
                        continue
                    if item.get("type") and item.get("type") != "movie":
                        continue
                    # 归属先记：重复出现的片（已在其他榜单采过）也要记下它在这个榜的名次
                    memberships.append((name, start + offset + 1, subject_id))
                    if subject_id in seen or subject_id in exclude:
                        continue
                    seen.add(subject_id)
                    cards.append((name, start + offset + 1, item))
                    if limit and len(cards) >= limit:
                        logger.info("榜单 %s 新增 %s 部（累计 %s，够用即停）", label, len(cards) - before, len(cards))
                        return cards, memberships
                total = safe_int(payload.get("total"), 0) or 0
                start += len(items)
                # 不同榜单的单页容量不一样：Top250 一次给 250 条，
                # 高分榜 / 经典榜一次只给 20 条（count 参数被忽略）。
                # 所以不能按「本页没满就到底了」判断，只能看 total，并设页数上限兜底。
                pages += 1
                if not total or start >= total or pages >= max_pages:
                    break
            logger.info("榜单 %s 新增 %s 部（累计 %s）", label, len(cards) - before, len(cards))
        return cards, memberships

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
            kind="detail",
        )

    def interests(self, subject_id: str, start: int = 0, count: int = 50, order_by: str = "hot") -> dict[str, Any]:
        return self._get(
            f"movie/{subject_id}/interests",
            params={"start": start, "count": min(count, 50), "order_by": order_by},
            referer=f"https://m.douban.com/movie/subject/{subject_id}/",
            kind="interest",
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


_YEAR_RE = re.compile(r"(\d{4})")

# 短卡片只剩「年份 / 一段文字」时，用这张表判断那段是类型还是地区
_GENRE_HINTS = frozenset(
    "剧情 喜剧 动作 爱情 科幻 动画 悬疑 惊悚 恐怖 犯罪 同性 音乐 歌舞 传记 历史 战争 西部 "
    "奇幻 冒险 灾难 武侠 古装 运动 家庭 儿童 纪录 短片 情色 黑色电影 真人秀 脱口秀".split()
)


def parse_card_subtitle(text: str) -> dict[str, Any]:
    """拆 ``card_subtitle``。

    真实格式固定为 ``年份 / 地区 / 类型 / 导演 / 主演``，例如：

        1994 / 美国 / 剧情 犯罪 / 弗兰克·德拉邦特 / 蒂姆·罗宾斯 摩根·弗里曼

    但短板和剧集条目会缺段（只有 ``年份 / 类型``，或导演段直接省略），所以按段数
    宽容解析；拿不准的一律留空，宁缺毋错——这些字段会被下游当结构化维度用。
    """
    result: dict[str, Any] = {"year": None, "countries": [], "genres": [], "directors": [], "actors": []}
    parts = [clean_text(part) for part in clean_text(text).split("/")]
    parts = [part for part in parts if part]
    if not parts:
        return result

    year_match = _YEAR_RE.fullmatch(parts[0])
    if year_match:
        result["year"] = int(year_match.group(1))
        parts = parts[1:]

    if not parts:
        return result
    tokens = [part for part in parts[0].split() if part]
    if len(parts) == 1 and tokens and all(token in _GENRE_HINTS for token in tokens):
        result["genres"] = tokens
        return result
    result["countries"] = tokens
    if len(parts) >= 2:
        result["genres"] = [part for part in parts[1].split() if part]
    if len(parts) >= 3:
        # 第 3 段是导演（单人）还是主演（多人，空格分隔）靠空格判断
        tail = parts[2]
        if len(parts) >= 4:
            result["directors"] = [tail]
            result["actors"] = [part for part in " ".join(parts[3:]).split() if part]
        elif " " in tail:
            result["actors"] = [part for part in tail.split() if part]
        else:
            result["directors"] = [tail]
    return result


def _card_cover(item: dict[str, Any]) -> str:
    """卡片海报地址。

    豆瓣各榜单的卡片结构并不统一，同一个字段在不同 collection 里换位置：
    Top250 / 一周口碑给 ``cover_url`` + ``pic``，高分榜 / 经典榜 / 热映 / 待映
    只给 ``cover.url``，实时热门两处都有。早先只读前两种，导致非 Top250 进来的
    影片海报全空——片库一大半是灰块，现在按优先级把这些位置都试一遍。
    """
    pic = item.get("pic") or {}
    cover = item.get("cover") or {}
    if not isinstance(pic, dict):
        pic = {}
    if not isinstance(cover, dict):
        cover = {}
    for candidate in (
        item.get("cover_url"),
        pic.get("large"),
        pic.get("normal"),
        cover.get("url"),
        cover.get("large"),
    ):
        value = clean_text(candidate or "")
        if value.startswith("http"):
            return value
    photos = item.get("photos") or []
    if isinstance(photos, list):
        for photo in photos:
            if isinstance(photo, dict):
                value = clean_text(photo.get("url") or "")
                if value.startswith("http"):
                    return value
    return ""


def card_to_ods_rows(item: dict[str, Any], crawl_time: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """把榜单卡片映射成 (movie_row, credit_rows)。

    卡片没有片长、语言、别名，简介也只是「一句话评语」（如「希望让人自由。」），
    但片名 / 年份 / 地区 / 类型 / 导演 / 主演 / 评分 / 评分数 / 海报全都有。
    先这样入库保证片库规模，之后再挑高热度影片补详情——ETL 按 crawl_time 取最新，
    后补的行会自动覆盖这一行。
    """
    subject_id = str(item.get("id") or "").strip()
    title = clean_text(item.get("title"))
    if not subject_id or not title:
        raise DoubanError("卡片缺少 id 或 title")

    meta = parse_card_subtitle(str(item.get("card_subtitle") or ""))
    rating = item.get("rating") or {}
    cover = _card_cover(item)

    movie = {
        "subject_id": subject_id,
        "title": title,
        "original_title": title,
        "release_year": meta["year"],
        "release_date": "",
        "countries": join_multi(meta["countries"]),
        "genres": join_multi(meta["genres"]),
        "languages": "",
        "duration_min": None,
        "directors": join_multi(meta["directors"]),
        "screenwriters": "",
        "actors": join_multi(meta["actors"][:20]),
        "aka": "",
        "imdb_id": "",
        "douban_score": safe_float(rating.get("value")),
        "score_count": safe_int(rating.get("count"), 0) or 0,
        "star_dist": "",
        "intro": truncate(item.get("description") or "", 2000),
        "cover_url": cover,
        "detail_url": clean_text(item.get("url") or f"https://movie.douban.com/subject/{subject_id}/"),
        "crawl_time": crawl_time,
    }
    return movie, _credit_rows(subject_id, meta["directors"], meta["actors"], crawl_time)


def _credit_rows(
    subject_id: str, directors: list[str], actors: list[str], crawl_time: str
) -> list[dict[str, Any]]:
    credits: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for credit_type, names, cap in (("director", directors, 10), ("actor", actors, 20)):
        for order, name in enumerate(names[:cap]):
            person_id = _person_id(name)
            if (person_id, credit_type) in seen:
                continue
            seen.add((person_id, credit_type))
            credits.append(
                {
                    "subject_id": subject_id,
                    "person_id": person_id,
                    "person_name": name,
                    "credit_type": credit_type,
                    "role_name": "",
                    "order_no": order,
                    "crawl_time": crawl_time,
                }
            )
    return credits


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

    return movie, _credit_rows(subject_id, directors, actors, crawl_time)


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
