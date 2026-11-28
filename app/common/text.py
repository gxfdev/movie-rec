"""文本、数组与类型清洗工具。"""

from __future__ import annotations

import ast
import html
import re
from typing import Any, Iterable

_MULTI_SPLIT = re.compile(r"\s*[|/,、;；]\s*")
_WS = re.compile(r"[\t\r\n\u00a0]+")
_HTML_TAG = re.compile(r"<[^>]+>")


def clean_text(value: Any, max_len: int | None = None) -> str:
    if value is None:
        return ""
    text = html.unescape(str(value))
    text = _HTML_TAG.sub(" ", text)
    text = _WS.sub(" ", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    if max_len and len(text) > max_len:
        text = text[:max_len].rstrip()
    return text


def split_multi(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [clean_text(v) for v in value if clean_text(v)]
    text = clean_text(value)
    if not text:
        return []
    return [part for part in _MULTI_SPLIT.split(text) if part]


def to_list(value: Any) -> list[str]:
    """兼容 Hive 返回的数组字符串、Python list、竖线分隔字符串。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [clean_text(v) for v in value if clean_text(v)]
    text = str(value).strip()
    if not text or text in {"[]", "NULL", "null", "None"}:
        return []
    if text.startswith("[") and text.endswith("]"):
        try:
            parsed = ast.literal_eval(text)
            if isinstance(parsed, (list, tuple, set)):
                return [clean_text(v) for v in parsed if clean_text(v)]
        except (ValueError, SyntaxError):
            pass
        text = text[1:-1]
    return split_multi(text)


def to_map(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return {clean_text(k): clean_text(v) for k, v in value.items()}
    text = str(value).strip()
    if not text or text in {"{}", "NULL", "null", "None"}:
        return {}
    if text.startswith("{") and text.endswith("}"):
        try:
            parsed = ast.literal_eval(text)
            if isinstance(parsed, dict):
                return {clean_text(k): clean_text(v) for k, v in parsed.items()}
        except (ValueError, SyntaxError):
            pass
        text = text[1:-1]
    result: dict[str, str] = {}
    for part in text.split(","):
        if ":" in part:
            key, val = part.split(":", 1)
            result[clean_text(key)] = clean_text(val)
    return result


def safe_int(value: Any, default: int | None = None) -> int | None:
    if value is None or value == "":
        return default
    try:
        return int(float(str(value).replace(",", "").strip()))
    except (TypeError, ValueError):
        return default


def safe_float(value: Any, default: float | None = None) -> float | None:
    if value is None or value == "":
        return default
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return default


def truncate(value: Any, max_len: int) -> str:
    text = clean_text(value)
    return text[:max_len].rstrip() if len(text) > max_len else text


def parse_duration(text: Any) -> int | None:
    """支持 '142分钟'、'1小时52分钟'、'2h 3min'。"""
    raw = clean_text(text)
    if not raw:
        return None
    hour = re.search(r"(\d+)\s*(?:小时|时|h|hour)", raw, re.I)
    minute = re.search(r"(\d+)\s*(?:分钟|分|min)", raw, re.I)
    if hour or minute:
        return (int(hour.group(1)) * 60 if hour else 0) + (int(minute.group(1)) if minute else 0)
    num = re.search(r"\d+", raw)
    return int(num.group(0)) if num else None


def parse_year(text: Any, fallback: Any = None) -> int | None:
    if fallback is not None:
        year = safe_int(fallback)
        if year and 1900 <= year <= 2035:
            return year
    raw = clean_text(text)
    match = re.search(r"(18|19|20)\d{2}", raw)
    return int(match.group(0)) if match else None


def first_non_empty(*values: Any) -> str:
    for value in values:
        text = clean_text(value)
        if text:
            return text
    return ""


def join_multi(values: Iterable[Any], sep: str = "|") -> str:
    cleaned = [clean_text(v) for v in values]
    return sep.join(v for v in cleaned if v)


def split_csv(value: Any) -> list[str]:
    return split_multi(value)
