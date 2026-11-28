"""合规限速采集主流程。

用法：
    python -m crawler.run --mode full --limit 50
    python -m crawler.run --mode incremental

设计要点：
  - 严格遵守 robots.txt（可通过配置关闭，仅在获得授权时使用）
  - 全局限速 + 随机抖动，Redis 去重，失败熔断与冷却
  - 原始 HTML 落地 /failed，结构化 TSV 落地 /raw/dt=...，再经 WebHDFS 上传
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import time
import urllib.robotparser
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests

from common.config import (
    cfg,
    env,
    failed_dir,
    log_dir,
    raw_dir,
    state_dir,
    today_str,
)
from common.logging import get_logger, set_task
from common.redis_client import get_redis
from common.schema import (
    CREDIT_FIELDS,
    CRAWL_LOG_FIELDS,
    MOVIE_FIELDS,
    ODS_COLUMNS,
    RATING_FIELDS,
)
from common.tasks import TaskRun, normalize_dt
from common.text import join_multi, truncate
from common.webhdfs import WebHDFS
from crawler import parser

logger = get_logger("crawler.run", component="crawler")


class Cooldown(RuntimeError):
    pass


@dataclass
class FetchResult:
    text: str
    status: int
    cost_ms: int
    retries: int


class RateLimiter:
    """单机令牌间隔：每个 host 两次请求之间至少间隔 1/qps 秒 + 抖动。"""

    def __init__(self, qps: float, jitter: float) -> None:
        self.interval = 1.0 / max(qps, 0.01)
        self.jitter = max(0.0, float(jitter))
        self.last: dict[str, float] = {}

    def wait(self, host: str) -> None:
        now = time.monotonic()
        previous = self.last.get(host, 0.0)
        delay = self.interval + (random.random() * self.jitter if self.jitter else 0.0)
        if now - previous < delay:
            time.sleep(delay - (now - previous))
        self.last[host] = time.monotonic()

    @property
    def max_per_minute(self) -> int:
        return max(1, int(60 / self.interval))


class Robots:
    def __init__(self, session: requests.Session, respect: bool) -> None:
        self.session = session
        self.respect = respect
        self.cache: dict[str, urllib.robotparser.RobotFileParser] = {}
        self.cache_dir = Path(state_dir()) / "robots"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def allowed(self, url: str) -> bool:
        if not self.respect:
            return True
        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        robot = self.cache.get(base)
        if robot is None:
            robot = urllib.robotparser.RobotFileParser()
            robots_url = base + "/robots.txt"
            try:
                response = self.session.get(robots_url, timeout=10)
                if response.status_code == 200 and response.text:
                    robot.parse(response.text.splitlines())
                else:
                    robot.parse([])
            except Exception as exc:
                logger.warning("robots fetch failed %s: %s", robots_url, exc)
                cache_file = self.cache_dir / f"{parsed.netloc}.txt"
                if cache_file.exists():
                    robot.parse(cache_file.read_text(encoding="utf-8", errors="replace").splitlines())
                else:
                    robot.parse([])
            self.cache[base] = robot
        try:
            return robot.can_fetch("*", url)
        except Exception:
            return False


class Crawler:
    def __init__(self, mode: str, limit: int, max_pages: int, dt: str) -> None:
        self.mode = mode
        self.limit = limit
        self.max_pages = max_pages
        self.dt = dt
        self.qps = float(cfg("crawler.qps", 0.33))
        self.max_retry = int(cfg("crawler.max_retry", 3))
        self.backoff_base = float(cfg("crawler.backoff_base", 2))
        self.cooldown_minutes = int(cfg("crawler.cooldown_minutes", 30))
        self.max_comments_pages = int(cfg("crawler.max_comments_pages", 10))
        self.incremental_days = int(cfg("crawler.incremental_days", 7))
        self.respect_robots = bool(cfg("crawler.respect_robots", True))
        self.user_agent = str(cfg("crawler.user_agent", "MovieRecBot/1.0"))

        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": self.user_agent,
                "Accept-Language": "zh-CN,zh;q=0.9",
            }
        )
        self.limiter = RateLimiter(self.qps, float(cfg("crawler.jitter_seconds", 2.0)))
        self.robots = Robots(self.session, self.respect_robots)
        self.redis = self._redis()
        self.run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.raw_dt = Path(raw_dir()) / f"dt={self.dt}"
        self.raw_dt.mkdir(parents=True, exist_ok=True)

        self.movies: list[dict[str, Any]] = []
        self.credits: list[dict[str, Any]] = []
        self.ratings: list[dict[str, Any]] = []
        self.logs: list[dict[str, Any]] = []
        self.consecutive_failures = 0
        self.pages_fetched = 0

    @staticmethod
    def _redis():
        try:
            client = get_redis()
            client.ping()
            return client
        except Exception as exc:
            logger.warning("redis unavailable, crawler degrades to local state: %s", exc)
            return None

    # ---------------- 限速 / 熔断 ----------------
    def cooldown_remaining(self) -> int:
        if self.redis is None:
            return 0
        try:
            until = int(self.redis.get("crawl:cooldown") or 0)
        except Exception:
            return 0
        return max(0, until - int(time.time()))

    def enter_cooldown(self, reason: str) -> None:
        until = int(time.time()) + self.cooldown_minutes * 60
        if self.redis is not None:
            try:
                self.redis.set("crawl:cooldown", until, ex=self.cooldown_minutes * 60 + 60)
            except Exception:
                pass
        logger.error("circuit breaker opened for %s min: %s", self.cooldown_minutes, reason)

    def fetch(self, url: str, url_type: str, task_id: str) -> FetchResult:
        remain = self.cooldown_remaining()
        if remain:
            raise Cooldown(f"冷却中，剩余 {remain}s")
        if not self.robots.allowed(url):
            self._log(task_id, url, url_type, 0, 0, 0, "SKIP", "robots.txt disallow")
            return FetchResult("", 0, 0, 0)

        started = time.perf_counter()
        retries = 0
        last_error = ""
        for attempt in range(self.max_retry + 1):
            self.limiter.wait(urlparse(url).netloc)
            if self.pages_fetched >= self.max_pages:
                raise Cooldown(f"达到单次运行上限 {self.max_pages} 页")
            try:
                response = self.session.get(url, timeout=20)
                self.pages_fetched += 1
            except requests.RequestException as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                retries = attempt + 1
                time.sleep(min(60, self.backoff_base ** (attempt + 1)))
                continue

            cost_ms = int((time.perf_counter() - started) * 1000)
            if parser.is_captcha_page(response.text):
                last_error = "captcha/anti-bot page"
                retries = attempt + 1
                self.consecutive_failures += 1
                if self.consecutive_failures >= 5:
                    self.enter_cooldown(last_error)
                    raise Cooldown(last_error)
                time.sleep(min(60, self.backoff_base ** (attempt + 1)))
                continue
            if response.status_code != 200:
                last_error = f"HTTP {response.status_code}"
                retries = attempt + 1
                self.consecutive_failures += 1
                if response.status_code in {403, 429, 503} and self.consecutive_failures >= 5:
                    self.enter_cooldown(last_error)
                    raise Cooldown(last_error)
                time.sleep(min(60, self.backoff_base ** (attempt + 1)))
                continue

            self.consecutive_failures = 0
            self._log(task_id, url, url_type, response.status_code, cost_ms, retries, "OK", "")
            return FetchResult(response.text, response.status_code, cost_ms, retries)

        self._log(task_id, url, url_type, 0, int((time.perf_counter() - started) * 1000), retries, "FAIL", last_error)
        self.consecutive_failures += 1
        return FetchResult("", 0, int((time.perf_counter() - started) * 1000), retries)

    def _log(
        self,
        task_id: str,
        url: str,
        url_type: str,
        status: int,
        cost_ms: int,
        retries: int,
        result: str,
        error: str,
    ) -> None:
        self.logs.append(
            dict(
                zip(
                    CRAWL_LOG_FIELDS,
                    (
                        task_id,
                        url,
                        url_type,
                        status,
                        cost_ms,
                        retries,
                        result,
                        truncate(error, 300),
                        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    ),
                )
            )
        )

    # ---------------- 去重 / 增量 ----------------
    def seen_movie(self, subject_id: str) -> bool:
        if self.redis is None:
            state_file = Path(state_dir()) / "seen_movies.txt"
            if not state_file.exists():
                return False
            return subject_id in set(state_file.read_text(encoding="utf-8").splitlines())
        try:
            return bool(self.redis.sismember("crawl:seen:movie", subject_id))
        except Exception:
            return False

    def mark_movie(self, subject_id: str, movie: dict[str, Any]) -> None:
        if self.redis is None:
            state_file = Path(state_dir()) / "seen_movies.txt"
            with state_file.open("a", encoding="utf-8") as fh:
                fh.write(subject_id + "\n")
            return
        try:
            pipe = self.redis.pipeline(transaction=False)
            pipe.sadd("crawl:seen:movie", subject_id)
            pipe.set(
                f"crawl:meta:{subject_id}",
                json.dumps(
                    {
                        "score_count": movie.get("score_count"),
                        "crawl_time": movie.get("crawl_time"),
                    },
                    ensure_ascii=False,
                ),
                ex=30 * 86400,
            )
            pipe.execute()
        except Exception:
            pass

    def need_refresh(self, subject_id: str, score_count: int | None) -> bool:
        if self.mode == "full":
            return True
        if self.redis is None:
            return not self.seen_movie(subject_id)
        try:
            raw = self.redis.get(f"crawl:meta:{subject_id}")
        except Exception:
            raw = None
        if not raw:
            return True
        try:
            meta = json.loads(raw)
            crawled = datetime.fromisoformat(str(meta["crawl_time"]))
        except Exception:
            return True
        if datetime.now() - crawled > timedelta(days=self.incremental_days):
            return True
        previous = int(meta.get("score_count") or 0)
        current = int(score_count or 0)
        threshold = float(cfg("crawler.score_change_threshold", 0.01))
        if previous <= 0:
            return True
        return abs(current - previous) / previous >= threshold

    def comment_page_done(self, subject_id: str, page: int) -> bool:
        if self.redis is None or self.mode == "full":
            return False
        try:
            return bool(self.redis.sismember(f"crawl:comments:{subject_id}", page))
        except Exception:
            return False

    def mark_comment_page(self, subject_id: str, page: int) -> None:
        if self.redis is None:
            return
        try:
            self.redis.sadd(f"crawl:comments:{subject_id}", page)
            self.redis.expire(f"crawl:comments:{subject_id}", 30 * 86400)
        except Exception:
            pass

    # ---------------- 主流程 ----------------
    def discover(self, task_id: str) -> list[str]:
        ids: list[str] = []
        seeds = cfg("crawler.seeds", []) or []
        for seed in seeds:
            if not isinstance(seed, str) or not seed.strip():
                continue
            if "start=" in seed:
                starts = [None]
            else:
                starts = list(range(0, 250, 25))
            for start in starts:
                url = seed if start is None else (
                    seed + ("&" if "?" in seed else "?") + f"start={start}"
                )
                result = self.fetch(url, "list", task_id)
                if not result.text:
                    break
                found = parser.parse_list_page(result.text)
                ids.extend(found)
                if len(found) < 20:
                    break
            if self.limit and len(set(ids)) >= self.limit:
                break
        unique = list(dict.fromkeys(ids))
        return unique[: self.limit] if self.limit else unique

    def crawl_movie(self, subject_id: str, task_id: str) -> None:
        url = f"https://movie.douban.com/subject/{subject_id}/"
        result = self.fetch(url, "detail", task_id)
        if not result.text:
            self._save_failed(subject_id, "detail", "")
            return
        try:
            movie, credits = parser.parse_subject(result.text, url)
        except parser.ParseError as exc:
            logger.warning("parse movie %s failed: %s", subject_id, exc)
            self._save_failed(subject_id, "detail", result.text)
            self._log(task_id, url, "detail", result.status, result.cost_ms, result.retries, "PARSE_FAIL", str(exc))
            return

        if not self.need_refresh(subject_id, movie.get("score_count")):
            logger.info("skip unchanged movie %s", subject_id)
            self._log(task_id, url, "detail", result.status, result.cost_ms, result.retries, "SKIP", "no change")
            return

        self.movies.append(movie)
        self.credits.extend(credits)
        self.mark_movie(subject_id, movie)

        if self.mode in {"full", "incremental"}:
            self.crawl_comments(subject_id, movie, task_id)

    def crawl_comments(self, subject_id: str, movie: dict[str, Any], task_id: str) -> None:
        max_pages = min(self.max_comments_pages, 1000)
        for page in range(max_pages):
            start = page * 20
            url = (
                f"https://movie.douban.com/subject/{subject_id}/comments"
                f"?start={start}&limit=20&status=P&sort=new_score"
            )
            if self.comment_page_done(subject_id, page):
                continue
            result = self.fetch(url, "comment", task_id)
            if not result.text:
                self._save_failed(f"{subject_id}_comments_{page}", "comment", "")
                break
            rows = parser.parse_comments(result.text, subject_id, movie["crawl_time"])
            if not rows:
                break
            self.ratings.extend(rows)
            self.mark_comment_page(subject_id, page)

    def _save_failed(self, name: str, kind: str, html: str) -> None:
        directory = Path(failed_dir()) / self.dt
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{name}_{kind}_{self.run_id}.html"
        try:
            path.write_text(html or "", encoding="utf-8")
        except OSError:
            pass

    # ---------------- 落地与上传 ----------------
    @staticmethod
    def _write_tsv(path: Path, rows: list[dict[str, Any]], fields: tuple[str, ...]) -> None:
        with path.open("w", encoding="utf-8", newline="\n") as fh:
            for row in rows:
                values = [
                    ("" if row.get(field) is None else str(row.get(field)))
                    .replace("\x01", " ")
                    .replace("\n", " ")
                    .replace("\t", " ")
                    for field in fields
                ]
                fh.write("\x01".join(values) + "\n")

    def persist(self) -> dict[str, int]:
        files: dict[str, Path] = {}
        datasets = (
            ("movie", self.movies, MOVIE_FIELDS),
            ("movie_credit", self.credits, CREDIT_FIELDS),
            ("user_rating", self.ratings, RATING_FIELDS),
            ("crawl_log", self.logs, CRAWL_LOG_FIELDS),
        )
        for name, rows, fields in datasets:
            path = self.raw_dt / f"{name}_{self.run_id}.tsv"
            self._write_tsv(path, rows, fields)
            files[name] = path
        return {name: len(rows) for name, rows, _ in datasets if name != "crawl_log"} | {
            "crawl_log": len(self.logs)
        }

    def upload(self, files: dict[str, Path]) -> None:
        try:
            webhdfs = WebHDFS()
        except Exception as exc:
            logger.warning("WebHDFS unavailable, data kept locally: %s", exc)
            return
        for name, path in files.items():
            remote_dir = f"/warehouse/ods/{name}/dt={self.dt}"
            try:
                webhdfs.ensure_dir(remote_dir)
                webhdfs.upload(path, f"{remote_dir}/{path.name}")
            except Exception as exc:
                logger.warning("upload %s failed, data kept locally: %s", name, exc)

    def run(self) -> dict[str, int]:
        with TaskRun("crawler", self.dt) as task:
            subject_ids = self.discover(self.task_id())
            logger.info("discovered %s subject ids", len(subject_ids))
            for subject_id in subject_ids:
                try:
                    self.crawl_movie(subject_id, self.task_id())
                except Cooldown as exc:
                    logger.warning("crawler stopped: %s", exc)
                    break
                except Exception as exc:
                    logger.exception("crawl movie %s failed: %s", subject_id, exc)
            counts = self.persist()
            self.upload({name: self.raw_dt / f"{name}_{self.run_id}.tsv" for name in ODS_COLUMNS})
            task.set_rows(counts.get("movie", 0))
            logger.info("crawler done counts=%s pages=%s", counts, self.pages_fetched)
            return counts

    @staticmethod
    def task_id() -> str:
        return datetime.now().strftime("%Y%m%d%H%M%S")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MovieRec crawler")
    parser.add_argument("--mode", choices=("full", "incremental", "comments"), default="incremental")
    parser.add_argument("--limit", type=int, default=0, help="最多采集多少部影片，0 表示不限")
    parser.add_argument("--max-pages", type=int, default=0, help="覆盖配置中的单次页数上限")
    parser.add_argument("--dt", default=today_str())
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    set_task("crawler")
    log_dir("crawler")
    dt = normalize_dt(args.dt)
    crawler = Crawler(args.mode, args.limit, args.max_pages, dt)
    crawler.run()


if __name__ == "__main__":
    main()
