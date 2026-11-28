"""ODS 层数据契约。

采集器（crawler）与数据源同步器（datasource）必须按同一套字段顺序落地 TSV，
否则 Hive 外部表会读错列。任何字段新增/调整只改这里。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable, Sequence

SEPARATOR = "\x01"

ODS_COLUMNS = (
    "movie",
    "movie_credit",
    "user_rating",
    "crawl_log",
)

MOVIE_FIELDS = (
    "subject_id",
    "title",
    "original_title",
    "release_year",
    "release_date",
    "countries",
    "genres",
    "languages",
    "duration_min",
    "directors",
    "screenwriters",
    "actors",
    "aka",
    "imdb_id",
    "douban_score",
    "score_count",
    "star_dist",
    "intro",
    "cover_url",
    "detail_url",
    "crawl_time",
)

CREDIT_FIELDS = (
    "subject_id",
    "person_id",
    "person_name",
    "credit_type",
    "role_name",
    "order_no",
    "crawl_time",
)

RATING_FIELDS = (
    "user_hash",
    "subject_id",
    "rating",
    "useful_count",
    "comment_time",
    "comment_digest",
    "crawl_time",
)

# 榜单名次：豆瓣各个 collection 的实时排位，首页「热播排名」直接消费这张表。
CHART_FIELDS = (
    "chart_key",
    "chart_name",
    "rank_no",
    "subject_id",
    "crawl_time",
)

CRAWL_LOG_FIELDS = (
    "task_id",
    "url",
    "url_type",
    "http_status",
    "cost_ms",
    "retry_times",
    "result",
    "error_msg",
    "crawl_time",
)

DATASETS: dict[str, Sequence[str]] = {
    "movie": MOVIE_FIELDS,
    "movie_credit": CREDIT_FIELDS,
    "user_rating": RATING_FIELDS,
    "chart": CHART_FIELDS,
    "crawl_log": CRAWL_LOG_FIELDS,
}


def _sanitize(value: Any) -> str:
    if value is None:
        return ""
    text = str(value)
    return (
        text.replace(SEPARATOR, " ")
        .replace("\n", " ")
        .replace("\r", " ")
        .replace("\t", " ")
        .strip()
    )


def write_tsv(path: str | os.PathLike[str], rows: Iterable[dict[str, Any]], fields: Sequence[str]) -> int:
    """按 \\001 分隔写 TSV，返回行数。空结果也会创建空文件，保证分区目录存在。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(SEPARATOR.join(_sanitize(row.get(field)) for field in fields) + "\n")
            count += 1
    return count
