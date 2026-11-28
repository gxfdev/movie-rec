"""补全榜单卡片缺失的长简介与海报。

背景：豆瓣榜单接口里只有 Top250 那种精选榜会带海报，高分榜 / 热门榜 / 热映榜
返回的卡片 ``cover_url``、``pic``、``photos`` 全是空的——手机上刷确实显示封面，
但接口不给。详情接口 ``movie/{id}`` 又被单独限流（400 + code 1309），走不通。

能走通的是移动端 HTML 页面 ``m.douban.com/movie/subject/{id}/``，它的 meta 里
两样东西都在：

    <meta property="og:image" content="https://qnmob3-sign.doubanio.com/view/photo/large/public/p2924038747.jpg?auth_key=...">
    <meta name="description" content="汉密尔顿豆瓣评分：9.6 简介：...">

og:image 带签名（会过期），所以只取里面的 photo id，换成固定图床地址
``https://img3.doubanio.com/view/photo/m_ratio_poster/public/{pid}.jpg`` 入库——
同一个 photo id 在 img2 / img3 / img9 上都能取到，没有过期问题。

用法：
  python -m datasource.backfill_intro --dt 2026-11-28             # 补全部短板
  python -m datasource.backfill_intro --dt 2026-11-28 --limit 200
  python -m datasource.backfill_intro --dt 2026-11-28 --no-upload
"""

from __future__ import annotations

import argparse
import html
import random
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import requests

from common.config import raw_dir, today_str
from common.logging import get_logger, set_task
from common.schema import MOVIE_FIELDS, SEPARATOR, write_tsv
from common.webhdfs import WebHDFS
from datasource.douban import DEFAULT_UA, now_text

logger = get_logger("datasource.backfill_intro", component="crawler")

MOBILE = "https://m.douban.com/movie/subject/{subject_id}/"
# 固定图床：同一 photo id 在 img2/img3/img9 上都可取，这里固定 img3
POSTER = "https://img3.doubanio.com/view/photo/m_ratio_poster/public/{photo_id}"
MIN_INTRO = 40          # 短于这个长度就认为只有一句话评语
# 移动端网页也有窗口配额：实测一个窗口约 240 页就返回 403，之后要等几分钟。
# 命中 403 不能当成"这部片没数据"，要停一会儿再继续，否则整轮全废。
BLOCK_STATUS = {403, 418, 429}
COOLDOWN_SECONDS = 300
COOLDOWN_MAX = 600      # 单次最长等待，避免越滚越久
MAX_COOLDOWNS = 30      # 放宽次数：一次跑不完就慢慢磨，反正它会自己醒过来
OG_RE = re.compile(r'<meta\s+property="og:image"\s+content="(.*?)"', re.S)
DESC_RE = re.compile(r'<meta\s+name="description"\s+content="(.*?)"', re.S)
PHOTO_RE = re.compile(r"/public/(p\d+\.jpe?g)")


def _load_rows(dt: str) -> dict[str, dict[str, Any]]:
    """把该 dt 下所有 movie TSV 读成一个 subject_id -> 行 的字典（后写的覆盖先写的）。"""
    rows: dict[str, dict[str, Any]] = {}
    for path in sorted((Path(raw_dir()) / f"dt={dt}").glob("movie_*.tsv")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            cols = line.split(SEPARATOR)
            if len(cols) != len(MOVIE_FIELDS):
                continue
            rows[cols[0]] = dict(zip(MOVIE_FIELDS, cols))
    return rows


def _clean_intro(description: str, title: str) -> str:
    """从 meta description 里摘出简介正文。

    原始形如「肖申克的救赎豆瓣评分：9.7 简介：一场谋杀案使银行家安迪…」，
    要把前面那截评分前缀切掉。
    """
    text = html.unescape(description or "").strip()
    marker = text.find("简介：")
    if marker >= 0:
        text = text[marker + 3 :]
    else:
        prefix = f"{title}豆瓣评分："
        if text.startswith(prefix):
            text = text[len(prefix) :].lstrip("0123456789. ")
    return text.strip()


def _dump(rows: list[dict[str, Any]], dt: str, upload: bool, tag: str = "") -> Path:
    """把补好的行写成新 TSV 并上传，供 ETL 按 crawl_time 覆盖旧行。"""
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = Path(raw_dir()) / f"dt={dt}" / f"movie_{run_id}{tag}.tsv"
    count = write_tsv(path, rows, MOVIE_FIELDS)
    logger.info("落盘 %s 行 -> %s", count, path)
    if upload:
        try:
            client = WebHDFS()
            remote_dir = f"/warehouse/ods/movie/dt={dt}"
            client.ensure_dir(remote_dir)
            client.upload(path, f"{remote_dir}/{path.name}")
        except Exception as exc:  # noqa: BLE001
            logger.warning("上传 HDFS 失败：%s", exc)
    return path


def _needs_work(row: dict[str, Any]) -> bool:
    no_cover = not (row.get("cover_url") or "").startswith("http")
    short_intro = len(row.get("intro") or "") < MIN_INTRO
    return no_cover or short_intro


def _fetch(session: requests.Session, subject_id: str, row: dict[str, Any]) -> tuple[str, str]:
    """返回 (intro, cover_url)，取不到的留空。"""
    response = session.get(MOBILE.format(subject_id=subject_id), timeout=20)
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code}")
    page = response.text

    intro = ""
    desc = DESC_RE.search(page)
    if desc:
        intro = _clean_intro(desc.group(1), row.get("title") or "")

    cover = ""
    og = OG_RE.search(page)
    if og:
        photo = PHOTO_RE.search(html.unescape(og.group(1)))
        if photo:
            cover = POSTER.format(photo_id=photo.group(1))
    return intro, cover


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="豆瓣简介 / 海报补全")
    parser.add_argument("--dt", default=today_str())
    parser.add_argument("--limit", type=int, default=0, help="最多补多少部，0 表示不限")
    parser.add_argument("--min-interval", type=float, default=1.2, help="两次请求之间的最小间隔秒数")
    parser.add_argument("--no-upload", action="store_true")
    args = parser.parse_args(argv)

    set_task("datasource")
    rows = _load_rows(args.dt)
    todo = [row for row in rows.values() if _needs_work(row)]
    # 缺海报的排前面：首页「最新上映」那排全是没图的新片，视觉上最扎眼
    todo.sort(
        key=lambda row: (
            0 if not (row.get("cover_url") or "").startswith("http") else 1,
            -int(row.get("score_count") or 0),
        )
    )
    if args.limit:
        todo = todo[: args.limit]
    logger.info("共 %s 部影片，其中 %s 部缺简介或海报", len(rows), len(todo))
    if not todo:
        return 0

    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": DEFAULT_UA,
            "Referer": "https://m.douban.com/movie/",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
    )

    updated: list[dict[str, Any]] = []
    got_intro = got_cover = failed = 0
    cooldowns = 0
    for index, row in enumerate(todo, start=1):
        try:
            intro, cover = _fetch(session, row["subject_id"], row)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            blocked = any(str(code) in str(exc) for code in BLOCK_STATUS)
            if blocked:
                cooldowns += 1
                if cooldowns > MAX_COOLDOWNS:
                    logger.error("连续 %s 轮都被拦，先停下，下次再补", cooldowns - 1)
                    break
                wait = min(COOLDOWN_MAX, COOLDOWN_SECONDS * cooldowns)
                logger.warning("被限流（%s），等待 %ss 后继续（%s/%s）", exc, wait, cooldowns, MAX_COOLDOWNS)
                time.sleep(wait)
                continue
            logger.warning("补全 %s 失败：%s", row["subject_id"], exc)
            if failed >= 30 and not updated:
                logger.error("连续失败 %s 次，停止", failed)
                break
        else:
            filled = dict(row)
            changed = False
            if intro and len(intro) > len(row.get("intro") or ""):
                filled["intro"] = intro[:2000]
                got_intro += 1
                changed = True
            if cover and not (row.get("cover_url") or "").startswith("http"):
                filled["cover_url"] = cover
                got_cover += 1
                changed = True
            if changed:
                filled["crawl_time"] = now_text()
                updated.append(filled)
                if len(updated) >= 100:
                    # 一轮要跑半小时以上，分批落盘，被拦在半路也不丢已补的部分
                    _dump(updated, args.dt, not args.no_upload, f"_p{index}")
                    updated = []
        if index % 50 == 0:
            logger.info(
                "进度 %s/%s（简介 %s 部、海报 %s 部）", index, len(todo), got_intro, got_cover
            )
        time.sleep(args.min_interval + random.random())

    if updated:
        _dump(updated, args.dt, not args.no_upload)
    logger.info("本轮补全结束：简介 %s 部、海报 %s 部、失败 %s 部", got_intro, got_cover, failed)
    return 0 if (got_intro or got_cover) else 1


if __name__ == "__main__":
    sys.exit(main())
