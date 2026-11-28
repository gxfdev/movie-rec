"""豆瓣页面解析器（纯函数，便于离线修复与测试）。

站点结构会变化，解析失败统一抛 ParseError；run 会把原始 HTML 存到
data/failed/，便于离线复现。
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from common.security import hash_user_identifier
from common.text import clean_text, parse_duration, parse_year, safe_float, safe_int, truncate

SUBJECT_RE = re.compile(r"/subject/(\d+)")
CELEBRITY_RE = re.compile(r"/celebrity/(\d+)")
PEOPLE_RE = re.compile(r"/people/([^/]+)/?")
IMDB_RE = re.compile(r"tt\d+")
DATE_RE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
PHONE_RE = re.compile(r"(?<!\d)(?:1[3-9]\d{9}|\d{3,4}-\d{7,8})(?!\d)")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


class ParseError(RuntimeError):
    pass


def subject_id_from_url(url: str) -> str:
    match = SUBJECT_RE.search(url)
    if not match:
        raise ParseError(f"URL 中没有 subject id: {url}")
    return match.group(1)


def _person_id(href: str, name: str) -> str:
    match = CELEBRITY_RE.search(href or "")
    if match:
        return match.group(1)
    return hashlib.sha1(name.encode("utf-8")).hexdigest()[:16]


def _info_map(info) -> dict[str, str]:
    """把 #info 展开成 {标签: 值}。

    站点结构是 `<span class="pl">制片国家/地区:</span> 中国大陆<br/>`，
    值往往不在标签 span 内部，而 `get_text("\\n")` 会把标签和值拆到两行。
    这里按 DOM 顺序收集标签之后、下一个标签之前的所有兄弟节点，更稳。
    """
    if info is None:
        return {}
    result: dict[str, str] = {}
    for label_node in info.select("span.pl"):
        label = clean_text(label_node.get_text(" ")).rstrip(":：").strip()
        if not label:
            continue
        parts: list[str] = []
        for sibling in label_node.next_siblings:
            if getattr(sibling, "name", None) == "span" and "pl" in (sibling.get("class") or []):
                break
            if isinstance(sibling, str):
                parts.append(sibling)
            else:
                parts.append(sibling.get_text(" "))
        result[label] = clean_text(" ".join(parts)).lstrip(":：").strip()
    return result


def _label_value(info_map: dict[str, str], *labels: str) -> str:
    for label in labels:
        value = info_map.get(label, "")
        if value:
            return value
    return ""


def _split_slash(value: str) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in re.split(r"\s*/\s*", value) if part.strip()]


def _extract_star_dist(soup: BeautifulSoup) -> str:
    parts: list[str] = []
    for item in soup.select("div.ratings-on-weight div.item"):
        text = clean_text(item.get_text(" "))
        star = re.search(r"(\d)\s*星", text)
        percent = re.search(r"([\d.]+)\s*%", text)
        if star and percent:
            parts.append(f"{star.group(1)}:{percent.group(1)}")
    return ",".join(parts)


def _extract_intro(soup: BeautifulSoup) -> str:
    node = soup.select_one('span[property="v:summary"]')
    if node is None:
        node = soup.select_one("#link-report span")
    return truncate(node.get_text(" ", strip=True) if node else "", 2000)


def _extract_credits(soup: BeautifulSoup, subject_id: str, crawl_time: str) -> list[dict[str, Any]]:
    credits: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(name: str, credit_type: str, order: int, href: str = "", role: str = "") -> None:
        name = clean_text(name)
        if not name:
            return
        person_id = _person_id(href, name)
        key = (person_id, credit_type)
        if key in seen:
            return
        seen.add(key)
        credits.append(
            {
                "subject_id": subject_id,
                "person_id": person_id,
                "person_name": name,
                "credit_type": credit_type,
                "role_name": clean_text(role),
                "order_no": order,
                "crawl_time": crawl_time,
            }
        )

    info = soup.select_one("#info")
    if info is not None:
        info_map = _info_map(info)
        directors = info.select('a[rel="v:directedBy"]')
        for order, node in enumerate(directors):
            add(node.get_text(strip=True), "director", order, node.get("href", ""))
        if not directors:
            # 部分页面导演不是链接，回退到文本
            for order, name in enumerate(_split_slash(_label_value(info_map, "导演"))):
                add(name, "director", order)
        writers = info.select('a[rel="v:writer"]') + info.select('span[rel="v:writer"] a')
        for order, node in enumerate(writers):
            add(node.get_text(strip=True), "writer", order, node.get("href", ""))
        if not writers:
            # 编剧链接普遍没有 rel 标记，必须回退到 #info 文本
            for order, name in enumerate(_split_slash(_label_value(info_map, "编剧"))):
                add(name, "writer", order)
        for order, node in enumerate(info.select('a[rel="v:starring"]')[:20]):
            parent_text = clean_text(node.parent.get_text(" ")) if node.parent else ""
            role = ""
            if "饰" in parent_text:
                role = parent_text.split("饰", 1)[1].strip()
            add(node.get_text(strip=True), "actor", order, node.get("href", ""), role)

    if not credits:
        for order, item in enumerate(soup.select("#celebrity ul.celebrities-list li")):
            link = item.select_one("a")
            if not link:
                continue
            role_text = clean_text(item.select_one(".role").get_text(" ") if item.select_one(".role") else "")
            if "导演" in role_text:
                credit_type = "director"
            elif "编剧" in role_text:
                credit_type = "writer"
            else:
                credit_type = "actor"
            role_name = ""
            if "饰" in role_text:
                role_name = role_text.split("饰", 1)[1].strip()
            add(link.get_text(strip=True), credit_type, order, link.get("href", ""), role_name)
    return credits


def parse_subject(html: str, url: str, crawl_time: str | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not html or len(html) < 200:
        raise ParseError("HTML 内容为空或过短")
    soup = BeautifulSoup(html, "lxml")
    subject_id = subject_id_from_url(url)
    title_node = soup.select_one('span[property="v:itemreviewed"]')
    title = clean_text(title_node.get_text(" ") if title_node else "")
    if not title:
        h1 = soup.select_one("h1")
        title = clean_text(h1.get_text(" ") if h1 else "")
    if not title:
        raise ParseError("未解析到片名")

    year_text = clean_text(soup.select_one("span.year").get_text(" ") if soup.select_one("span.year") else "")
    release_nodes = soup.select('span[property="v:initialReleaseDate"]')
    release_dates = [clean_text(node.get("content") or node.get_text(" ")) for node in release_nodes]
    release_date = ""
    for raw in release_dates:
        match = DATE_RE.search(raw)
        if match:
            release_date = f"{int(match.group(1)):04d}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"
            break
    release_year = parse_year(year_text) or parse_year(release_date)

    info = soup.select_one("#info")
    info_map = _info_map(info)

    directors = [clean_text(node.get_text(" ")) for node in soup.select('a[rel="v:directedBy"]')]
    screenwriters = [
        clean_text(node.get_text(" "))
        for node in soup.select('a[rel="v:writer"]') + soup.select('span[rel="v:writer"] a')
    ]
    actors = [clean_text(node.get_text(" ")) for node in soup.select('a[rel="v:starring"]')][:20]
    genres = [clean_text(node.get_text(" ")) for node in soup.select('span[property="v:genre"]')]

    if not directors:
        directors = _split_slash(_label_value(info_map, "导演"))
    if not screenwriters:
        screenwriters = _split_slash(_label_value(info_map, "编剧"))
    if not actors:
        actors = _split_slash(_label_value(info_map, "主演"))[:20]
    if not genres:
        genres = _split_slash(_label_value(info_map, "类型"))

    countries = _split_slash(_label_value(info_map, "制片国家/地区", "制片国家"))
    languages = _split_slash(_label_value(info_map, "语言"))
    aka = _split_slash(_label_value(info_map, "又名"))
    imdb_id = ""
    imdb_node = soup.select_one('a[href*="imdb.com"]')
    if imdb_node:
        match = IMDB_RE.search(imdb_node.get("href", ""))
        imdb_id = match.group(0) if match else ""
    if not imdb_id:
        match = IMDB_RE.search(_label_value(info_map, "IMDb"))
        imdb_id = match.group(0) if match else ""

    rating_text = clean_text(
        soup.select_one("strong.rating_num").get_text(" ") if soup.select_one("strong.rating_num") else ""
    )
    douban_score = safe_float(rating_text)
    votes_text = clean_text(
        soup.select_one('span[property="v:votes"]').get_text(" ")
        if soup.select_one('span[property="v:votes"]')
        else ""
    )
    score_count = safe_int(votes_text.replace(",", ""), 0)
    duration_node = soup.select_one('span[property="v:runtime"]')
    duration_min = parse_duration(duration_node.get_text(" ") if duration_node else "")
    if not duration_min:
        duration_min = parse_duration(info_map.get("片长", ""))

    cover_node = soup.select_one("#mainpic img")
    cover_url = cover_node.get("src", "") if cover_node else ""

    movie = {
        "subject_id": subject_id,
        "title": title,
        "original_title": title,
        "release_year": release_year,
        "release_date": release_date,
        "countries": "|".join(countries),
        "genres": "|".join(genres),
        "languages": "|".join(languages),
        "duration_min": duration_min,
        "directors": "|".join(directors),
        "screenwriters": "|".join(screenwriters),
        "actors": "|".join(actors[:20]),
        "aka": "|".join(aka),
        "imdb_id": imdb_id,
        "douban_score": douban_score,
        "score_count": score_count,
        "star_dist": _extract_star_dist(soup),
        "intro": _extract_intro(soup),
        "cover_url": cover_url,
        "detail_url": url,
        "crawl_time": crawl_time or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    credits = _extract_credits(soup, subject_id, movie["crawl_time"])
    return movie, credits


def _parse_rating_class(node: Any) -> int | None:
    classes = " ".join(node.get("class", [])) if node else ""
    match = re.search(r"allstar(\d)0", classes)
    if match:
        return int(match.group(1))
    title = node.get("title", "") if node else ""
    mapping = {"力荐": 5, "推荐": 4, "还行": 3, "较差": 2, "很差": 1}
    return mapping.get(title)


def _clean_comment(text: str) -> str:
    text = clean_text(text)
    text = PHONE_RE.sub("[已脱敏]", text)
    text = EMAIL_RE.sub("[已脱敏]", text)
    return truncate(text, 100)


def parse_comments(html: str, subject_id: str, crawl_time: str | None = None) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html, "lxml")
    crawl_time = crawl_time or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows: list[dict[str, Any]] = []
    for item in soup.select(".comment-item"):
        user_link = item.select_one(".comment-info a")
        if not user_link:
            continue
        href = user_link.get("href", "")
        match = PEOPLE_RE.search(href)
        raw_user = match.group(1) if match else user_link.get_text(strip=True)
        if not raw_user:
            continue
        rating_node = item.select_one(".comment-info .rating")
        rating = _parse_rating_class(rating_node)
        if rating is None:
            continue
        votes_node = item.select_one(".votes.vote-count") or item.select_one(".votes")
        useful_count = safe_int(clean_text(votes_node.get_text(" ")) if votes_node else "", 0)
        time_node = item.select_one(".comment-time")
        comment_time = ""
        if time_node:
            comment_time = clean_text(time_node.get("title") or time_node.get_text(" "))
        digest_node = item.select_one(".short")
        digest = _clean_comment(digest_node.get_text(" ") if digest_node else "")
        rows.append(
            {
                "user_hash": hash_user_identifier(raw_user),
                "subject_id": subject_id,
                "rating": rating,
                "useful_count": useful_count,
                "comment_time": comment_time,
                "comment_digest": digest,
                "crawl_time": crawl_time,
            }
        )
    return rows


def parse_list_page(html: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    ids: list[str] = []
    seen: set[str] = set()
    for link in soup.select('a[href*="/subject/"]'):
        match = SUBJECT_RE.search(link.get("href", ""))
        if not match:
            continue
        subject_id = match.group(1)
        if subject_id not in seen:
            seen.add(subject_id)
            ids.append(subject_id)
    return ids


def is_captcha_page(html: str) -> bool:
    sample = (html or "")[:5000].lower()
    return any(token in sample for token in ("captcha", "验证码", "异常请求", "sec.douban.com", "robot"))


def url_host(url: str) -> str:
    return urlparse(url).netloc
