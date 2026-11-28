"""海报代理。

豆瓣图床做的是 Referer 白名单，实测三种情况的响应：

    携带本站 Referer   -> 403
    完全不带 Referer   -> 418
    携带豆瓣站内 Referer -> 200 image/jpeg

浏览器直接 <img src="https://img2.doubanio.com/..."> 必然拿不到图，所以由服务端
带上豆瓣 Referer 取图，落盘缓存后再回给浏览器。缓存命中时零外网请求。
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

import requests
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, RedirectResponse

from api import services

router = APIRouter(tags=["image"])

SUBJECT_RE = re.compile(r"^[0-9A-Za-z_-]{1,32}$")
PLACEHOLDER = "/placeholder.svg"


def cache_dir() -> Path:
    path = Path(os.getenv("POSTER_DIR", "/data/posters"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _headers() -> dict[str, str]:
    return {
        "User-Agent": os.getenv(
            "DOUBAN_USER_AGENT",
            "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1",
        ),
        "Referer": os.getenv("POSTER_REFERER", "https://movie.douban.com/"),
        "Accept": "image/avif,image/webp,image/jpeg,image/png,*/*",
    }


def _download(url: str, target: Path) -> bool:
    """下载并原子写入，避免并发时读到半个文件。"""
    try:
        resp = requests.get(url, headers=_headers(), timeout=15)
    except requests.RequestException:
        return False
    if resp.status_code != 200 or not resp.content:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), suffix=".part")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(resp.content)
        os.replace(tmp, target)
    except OSError:
        Path(tmp).unlink(missing_ok=True)
        return False
    return True


@router.get("/img/{subject_id}")
def poster(subject_id: str):
    if not SUBJECT_RE.match(subject_id):
        raise HTTPException(status_code=400, detail="subject_id 非法")

    cached = cache_dir() / f"{subject_id}.jpg"
    if not cached.exists():
        movie = services.get_movie(subject_id)
        cover = (movie or {}).get("cover_url") or ""
        if not cover.startswith("http"):
            return RedirectResponse(PLACEHOLDER, status_code=302)
        if not _download(cover, cached):
            return RedirectResponse(PLACEHOLDER, status_code=302)

    return FileResponse(
        cached,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=2592000, immutable"},
    )
