"""真实数据同步器：把豆瓣 / MovieLens / TMDB 的真实数据落到 ODS 层。

用法：
  # 默认：豆瓣移动端公开接口，零 Key、零配置，元数据与真实评分一次拿全
  python -m datasource.sync

  # 指定数据源
  python -m datasource.sync --source douban --limit 300
  python -m datasource.sync --source movielens        # GroupLens 公开数据集，同样无需 Key
  python -m datasource.sync --source tmdb --pages 5   # 需 TMDB_API_KEY（可选增强）
  python -m datasource.sync --source both             # TMDB 元数据 + MovieLens 评分（需 Key）

注意：豆瓣与 TMDB 的影片 ID 是两套独立体系，不能混用。因此不存在"三源合并"，
      需要评分驱动的推荐时用 douban 或 movielens 单独跑即可。

产出的 TSV 与爬虫完全同构（common/schema.py），因此下游 ETL / 推荐 / API 无需任何改动。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from common.config import cfg, env, env_int, raw_dir, today_str
from common.logging import get_logger, set_task
from common.schema import CHART_FIELDS, CREDIT_FIELDS, MOVIE_FIELDS, RATING_FIELDS, SEPARATOR, _sanitize, write_tsv
from common.tasks import TaskRun, normalize_dt
from common.webhdfs import WebHDFS
from datasource import douban, movielens, tmdb

logger = get_logger("datasource.sync", component="crawler")

SOURCES = ("douban", "movielens", "tmdb", "both")


class TsvAppender:
    """边采边写。豆瓣一轮要跑一小时以上，中途断掉不该丢掉已采的部分。"""

    def __init__(self, path: Path, fields: tuple[str, ...]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.fields = fields
        self.count = 0
        self._fh = path.open("w", encoding="utf-8", newline="\n")

    def write(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            self._fh.write(SEPARATOR.join(_sanitize(row.get(field)) for field in self.fields) + "\n")
            self.count += 1

    def flush(self) -> None:
        """把缓冲区刷到磁盘。

        采集过程中要把文件传到 HDFS，不刷盘的话传上去的是缺尾巴的半截文件。
        """
        if not self._fh.closed:
            self._fh.flush()

    def close(self) -> None:
        if not self._fh.closed:
            self._fh.flush()
            self._fh.close()


def _interest_items(client: douban.DoubanClient, subject_id: str, pages: int) -> list[dict[str, Any]]:
    """抓取短评。第一页拿满才继续翻第二页——冷门片往往只有几条短评，
    多翻一页纯属浪费本就很紧的 IP 配额。
    """
    first = client.interests(subject_id, start=0, count=50)
    items = list(first.get("interests") or [])
    for page in range(1, max(1, pages)):
        if len(items) < 20:
            break
        try:
            payload = client.interests(subject_id, start=page * 50, count=50)
        except douban.DoubanRateLimited:
            raise
        except douban.DoubanError as exc:
            logger.warning("短评 %s 第 %s 页失败：%s", subject_id, page + 1, exc)
            break
        batch = payload.get("interests") or []
        if not batch:
            break
        items.extend(batch)
    return items


def _collect_douban(
    client: douban.DoubanClient,
    limit: int,
    interest_pages: int,
    crawl_time: str,
    collections: tuple[str, ...],
    appenders: dict[str, "TsvAppender"],
    flush_every: int = 200,
    on_flush: Callable[[], None] | None = None,
    detail_limit: int = 200,
) -> tuple[int, int, int, int]:
    """两段式采集。

    第一段只拉榜单卡片：一次请求 250 部，8 个榜单十来次请求就把一两千部片
    的片名/年份/地区/类型/导演/主演/评分/海报全部拿到手，立刻落盘。

    第二段挑评分数最高的 ``detail_limit`` 部补详情页（长简介、片长、语言、别名）
    并抓短评做协同过滤。第二段会跑很久且随时可能被限流，但它只影响"简介更全"
    和"推荐用的评分更多"，不会让第一段的片库白采——ETL 按 crawl_time 取最新，
    补到的行覆盖卡片行，没补到的仍是完整可用的卡片数据。
    """
    # 榜单卡片永远全量重采：一次请求 250 部，8 个榜三十来次请求就是豆瓣当下的完整快照。
    # 名次要每天跟着豆瓣走、评价人数和海报也要刷新，这里不能按「采过」跳过。
    cards, memberships = client.iter_collection_cards(collections, limit=limit)
    logger.info("豆瓣本轮榜单命中 %s 部（榜单归属 %s 条）", len(cards), len(memberships))

    movie_count = credit_count = rating_count = 0
    pending_movies: list[dict[str, Any]] = []
    pending_credits: list[dict[str, Any]] = []
    pending_ratings: list[dict[str, Any]] = []
    pending_charts: list[dict[str, Any]] = []
    chart_count = 0

    def flush() -> None:
        nonlocal movie_count, credit_count, rating_count, chart_count
        movie_count += len(pending_movies)
        credit_count += len(pending_credits)
        rating_count += len(pending_ratings)
        chart_count += len(pending_charts)
        if appenders:
            appenders["movie"].write(pending_movies)
            appenders["movie_credit"].write(pending_credits)
            appenders["user_rating"].write(pending_ratings)
            if "chart" in appenders:
                appenders["chart"].write(pending_charts)
            for appender in appenders.values():
                appender.flush()
        pending_movies.clear()
        pending_credits.clear()
        pending_ratings.clear()
        pending_charts.clear()
        if on_flush:
            # 边采边传 HDFS：采集要跑一两个小时，中途就能开始跑 ETL
            try:
                on_flush()
            except Exception as exc:  # noqa: BLE001
                logger.warning("增量上传失败（不影响采集）：%s", exc)

    # ---------------- 第一段：榜单卡片 ----------------
    ranked: list[tuple[int, str]] = []
    try:
        for collection_name, rank_no, item in cards:
            subject_id = str(item.get("id") or "").strip()
            try:
                movie_row, credit_rows = douban.card_to_ods_rows(item, crawl_time)
            except douban.DoubanError as exc:
                logger.warning("豆瓣卡片 %s 解析跳过：%s", subject_id, exc)
                continue
            pending_movies.append(movie_row)
            pending_credits.extend(credit_rows)
            ranked.append((movie_row["score_count"] or 0, subject_id))
            if len(pending_movies) >= flush_every:
                flush()

        # 名次按「榜单 × 影片」记，一部片挂几个榜就记几条；同名次行以
        # (chart_key, subject_id) 在 ADS 装载时去重
        for chart_key, rank_no, subject_id in memberships:
            pending_charts.append(
                {
                    "chart_key": chart_key,
                    "chart_name": douban.COLLECTION_LABELS.get(chart_key, chart_key),
                    "rank_no": rank_no,
                    "subject_id": subject_id,
                    "crawl_time": crawl_time,
                }
            )
        flush()
        logger.info("豆瓣榜单卡片入库 %s 部（影人 %s 条，榜单名次 %s 条）", movie_count, credit_count, chart_count)
    except douban.DoubanRateLimited:
        flush()
        raise

    # ---------------- 第二段：热门影片补详情 + 短评 ----------------
    if detail_limit <= 0:
        logger.info("detail_limit=0，跳过详情补全，仅保留榜单卡片数据")
        return movie_count, credit_count, rating_count, chart_count

    # 第二段才做增量轮换：详情 + 短评是 1 部多次请求，已抓过短评的片不必天天重抓。
    # 候选全部补过一遍就清空状态，下一轮从头覆盖，让评分慢慢积累。
    ranked.sort(reverse=True)
    order = [subject_id for _score, subject_id in ranked]
    skip_seen = (env("DOUBAN_SKIP_SEEN", "1") or "1").strip().lower() not in {"0", "false", "no"}
    done_before = douban.load_seen() if skip_seen else set()
    targets = [subject_id for subject_id in order if subject_id not in done_before]
    if not targets and order:
        logger.info("候选影片均已补过详情，重置增量状态，开始新一轮")
        douban.reset_seen()
        targets = list(order)
    targets = targets[:detail_limit]
    if not targets:
        flush()
        return movie_count, credit_count, rating_count, chart_count
    logger.info("开始补全 %s 部热门影片（详情 + 每部 %s 页短评）", len(targets), interest_pages)
    enriched = rated = 0
    detail_enabled = True
    finished: list[str] = []
    try:
        for index, subject_id in enumerate(targets, start=1):
            # 详情接口限额比榜单严得多，被掐住就整轮放弃补详情，但短评照抓——
            # 短评才是推荐算法的原料，优先级高于长简介。
            if detail_enabled:
                try:
                    payload = client.subject(subject_id)
                except douban.DoubanRateLimited:
                    flush()
                    raise
                except douban.DoubanError as exc:
                    if "detail" in client.blocked_kinds:
                        detail_enabled = False
                        logger.warning("详情接口被限流，本轮改为只抓短评：%s", exc)
                    else:
                        logger.warning("豆瓣影片 %s 详情跳过：%s", subject_id, exc)
                else:
                    try:
                        # 详情字段更全，crawl_time 用当前时间，ETL 会用它覆盖卡片行
                        movie_row, credit_rows = douban.to_ods_rows(payload, douban.now_text())
                    except douban.DoubanError as exc:
                        logger.warning("豆瓣影片 %s 解析跳过：%s", subject_id, exc)
                    else:
                        pending_movies.append(movie_row)
                        pending_credits.extend(credit_rows)
                        enriched += 1

            if detail_limit > 0 and interest_pages >= 0:
                try:
                    items = _interest_items(client, subject_id, interest_pages)
                except douban.DoubanRateLimited:
                    flush()
                    raise
                except douban.DoubanError as exc:
                    logger.warning("短评 %s 跳过：%s", subject_id, exc)
                    items = []
                if items:
                    pending_ratings.extend(douban.interests_to_ratings(items, subject_id, douban.now_text()))
                    rated += 1

            finished.append(subject_id)
            if index % 20 == 0:
                flush()
                logger.info(
                    "补全进度 %s/%s（详情 %s 部，短评覆盖 %s 部，累计评分 %s 条）",
                    index, len(targets), enriched, rated, rating_count + len(pending_ratings),
                )
    finally:
        # 中途被限流也要记下已完成的影片，下次从断点接着补，而不是重头来
        if finished:
            douban.mark_seen(finished)

    flush()
    logger.info("豆瓣采集完成：影片 %s 部、影人 %s 条、评分 %s 条", movie_count, credit_count, rating_count)
    return movie_count, credit_count, rating_count, chart_count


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


def _merge(base: list[dict[str, Any]], extra: list[dict[str, Any]]) -> None:
    """按 subject_id 合并，base 优先，extra 只补缺失的影片（原地修改）。

    仅用于 TMDB + MovieLens：两者的 subject_id 都是 ``links.csv`` 里的 tmdbId，
    属于同一套 ID 体系，合并是安全的。
    """
    known = {row["subject_id"] for row in base}
    for row in extra:
        if row["subject_id"] in known:
            continue
        known.add(row["subject_id"])
        base.append(row)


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
    limit: int = 0,
    interest_pages: int = -1,
    detail_limit: int = -1,
) -> dict[str, int]:
    crawl_time = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
    movies: list[dict[str, Any]] = []
    credits: list[dict[str, Any]] = []
    ratings: list[dict[str, Any]] = []
    charts: list[dict[str, Any]] = []

    use_douban = source == "douban"
    use_movielens = source in ("movielens", "both")
    use_tmdb = source in ("tmdb", "both")

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = Path(raw_dir()) / f"dt={dt}"
    target.mkdir(parents=True, exist_ok=True)
    files = {
        "movie": (target / f"movie_{run_id}.tsv", movies, MOVIE_FIELDS),
        "movie_credit": (target / f"movie_credit_{run_id}.tsv", credits, CREDIT_FIELDS),
        "user_rating": (target / f"user_rating_{run_id}.tsv", ratings, RATING_FIELDS),
        "chart": (target / f"chart_{run_id}.tsv", charts, CHART_FIELDS),
    }

    appenders: dict[str, TsvAppender] = {}
    counts: dict[str, int] = {}

    def upload_all() -> None:
        client_hdfs = WebHDFS()
        for name, (path, _rows, _fields) in files.items():
            remote_dir = f"/warehouse/ods/{name}/dt={dt}"
            client_hdfs.ensure_dir(remote_dir)
            client_hdfs.upload(path, f"{remote_dir}/{path.name}")

    if use_douban:
        client = douban.DoubanClient()
        try:
            client.ping()
        except douban.DoubanRateLimited as exc:
            # 开箱即用的底线：豆瓣被限流时不能让整站没数据，自动换 MovieLens
            logger.error("豆瓣不可用，自动降级到 MovieLens：%s", exc)
            print(
                "\n[提示] 豆瓣接口当前对你的出口 IP 做了限流（code 1309）。\n"
                "       这不是配置错误，也不影响部署——已自动改用 GroupLens MovieLens 真实数据集。\n"
                "       想恢复豆瓣源，任选其一：\n"
                "         1) 等 10~60 分钟，豆瓣会自动解除\n"
                "         2) 把 .env 里 DOUBAN_QPS 降到 0.3 再试\n"
                "         3) 在 .env 填 DOUBAN_COOKIE=<浏览器里 m.douban.com 的 Cookie> 提高限额\n",
                file=sys.stderr,
            )
            use_douban = False
            use_movielens = True
        else:
            pages_n = douban.interest_pages() if interest_pages < 0 else interest_pages
            appenders = {
                name: TsvAppender(path, fields)
                for name, (path, _rows, fields) in files.items()
            }
            try:
                movie_n, credit_n, rating_n, chart_n = _collect_douban(
                    client,
                    limit=limit or env_int("DOUBAN_LIMIT", int(cfg("datasource.douban.limit", 1200))),
                    interest_pages=pages_n,
                    crawl_time=crawl_time,
                    collections=douban.collections_from_config(),
                    appenders=appenders,
                    on_flush=upload_all if upload else None,
                    detail_limit=(
                        detail_limit
                        if detail_limit >= 0
                        else env_int("DOUBAN_DETAIL_LIMIT", int(cfg("datasource.douban.detail_limit", 200)))
                    ),
                )
                counts = {
                    "movie": movie_n,
                    "movie_credit": credit_n,
                    "user_rating": rating_n,
                    "chart": chart_n,
                }
            except douban.DoubanRateLimited as exc:
                logger.error("采集过程中被限流，已落盘部分数据：%s", exc)
                counts = {name: ap.count for name, ap in appenders.items()}
                if not counts.get("movie"):
                    use_douban = False
                    use_movielens = True
            finally:
                for appender in appenders.values():
                    appender.close()
                appenders = {}

    if use_tmdb:
        api_key = env("TMDB_API_KEY", "") or ""
        if not api_key:
            if source == "tmdb":
                raise SystemExit(
                    "未配置 TMDB_API_KEY。TMDB 只是可选增强源（海报/实时榜单/多语言简介）；\n"
                    "不需要 Key 请直接用默认的 --source douban 或 --source movielens。"
                )
            # both 模式没有 Key 就退化成纯 MovieLens，不报错
            logger.warning("未配置 TMDB_API_KEY，both 模式退化为仅 MovieLens")
            use_tmdb = False
        else:
            client_tmdb = tmdb.TMDBClient()
            client_tmdb.ping()
            t_movies, t_credits = _collect_tmdb(client_tmdb, pages, window, ids, crawl_time)
            movies, credits = t_movies, t_credits

    if use_movielens:
        try:
            directory = movielens.ensure_dataset(
                dataset
                or env("MOVIELENS_DIR", str(cfg("datasource.movielens.dir", "/data/movielens")))
                or "/data/movielens"
            )
            ml_movies, ml_credits, ml_ratings, _stats = movielens.load(
                directory,
                dt,
                min_ratings=min_ratings,
                min_user_ratings=min_user_ratings,
                crawl_time=crawl_time,
            )
        except Exception as exc:  # noqa: BLE001
            if source == "movielens":
                raise
            logger.warning("MovieLens 数据集不可用，跳过：%s", exc)
        else:
            if source == "movielens":
                movies, credits, ratings = ml_movies, ml_credits, ml_ratings
            else:
                # both：TMDB 与 MovieLens 通过 links.csv 的 tmdbId 对齐，subject_id 同一套体系
                _merge(movies, ml_movies)
                if use_tmdb:
                    credits.extend(ml_credits)
                ratings.extend(ml_ratings)

    if counts.get("movie"):
        logger.info("豆瓣数据已边采边落盘，跳过后置统一写盘")
    else:
        if not movies:
            raise SystemExit(
                "没有获取到任何影片数据。默认数据源 douban 不需要任何 Key，请检查网络可达性：\n"
                "  curl -s 'https://m.douban.com/rexxar/api/v2/movie/1292052' | head -c 200"
            )
        valid = {row["subject_id"] for row in movies}
        ratings = _filter_ratings(ratings, valid)
        counts = {}
        for name, (path, rows, fields) in files.items():
            counts[name] = write_tsv(path, rows, fields)
            logger.info("落盘 %s -> %s (%s 行)", name, path, counts[name])

    if upload:
        try:
            client_hdfs = WebHDFS()
        except Exception as exc:  # noqa: BLE001
            logger.warning("WebHDFS 不可用，数据保留在本地：%s", exc)
        else:
            for name, (path, _rows, _fields) in files.items():
                remote_dir = f"/warehouse/ods/{name}/dt={dt}"
                try:
                    client_hdfs.ensure_dir(remote_dir)
                    client_hdfs.upload(path, f"{remote_dir}/{path.name}")
                except Exception as exc:  # noqa: BLE001
                    logger.warning("上传 %s 失败：%s", name, exc)

    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MovieRec 真实数据同步")
    parser.add_argument(
        "--source",
        choices=SOURCES,
        default=(env("DATA_SOURCE", "douban") or "douban").strip().lower(),
        help="douban（默认，无需 Key）/ movielens（公开数据集）/ tmdb（需 Key）/ all",
    )
    parser.add_argument("--dt", default=today_str())
    parser.add_argument("--limit", type=int, default=0, help="豆瓣最多采集多少部，0 表示用配置默认值")
    parser.add_argument("--interest-pages", type=int, default=-1, help="每部影片抓多少页短评（50 条/页）")
    parser.add_argument(
        "--detail-limit",
        type=int,
        default=-1,
        help="补详情（长简介/片长/短评）的影片数，按评分人数取前 N；0 表示只入榜单卡片",
    )
    parser.add_argument("--pages", type=int, default=3, help="每个 TMDB 榜单抓取页数（每页 20 部）")
    parser.add_argument("--window", choices=("day", "week"), default="day")
    parser.add_argument("--ids", default="", help="指定影片 ID，逗号分隔（注意：豆瓣与 TMDB 的 ID 体系不同）")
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
            limit=args.limit,
            interest_pages=args.interest_pages,
            detail_limit=args.detail_limit,
        )
        task.set_rows(counts.get("movie", 0))
    logger.info("同步完成 counts=%s", counts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
