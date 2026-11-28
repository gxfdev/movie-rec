"""真实数据源适配层的单元测试。

说明：这里的 tmdb payload / csv 仅是**接口响应结构与文件格式的夹具**，
用于验证映射逻辑，不参与任何运行时数据；运行时数据一律来自
TMDB API 与 GroupLens MovieLens 数据集。
"""

import csv

from common.schema import CREDIT_FIELDS, MOVIE_FIELDS, RATING_FIELDS
from common.security import hash_user_identifier
from datasource import douban, movielens, tmdb


TMDB_PAYLOAD = {
    "id": 603,
    "title": "黑客帝国",
    "original_title": "The Matrix",
    "release_date": "1999-03-30",
    "runtime": 136,
    "vote_average": 8.2,
    "vote_count": 24500,
    "overview": "程序员尼奥发现自己生活在一个虚拟世界中。",
    "poster_path": "/abc123.jpg",
    "genres": [{"id": 28, "name": "动作"}, {"id": 878, "name": "科幻"}],
    "production_countries": [{"iso_3166_1": "US", "name": "United States of America"}],
    "spoken_languages": [{"iso_639_1": "en", "name": "English"}],
    "external_ids": {"imdb_id": "tt0133093"},
    "credits": {
        "crew": [
            {"id": 1, "name": "Lana Wachowski", "job": "Director"},
            {"id": 2, "name": "Lilly Wachowski", "job": "Director"},
            {"id": 3, "name": "Lana Wachowski", "job": "Writer"},
        ],
        "cast": [
            {"id": 6384, "name": "Keanu Reeves", "character": "Neo"},
            {"id": 2975, "name": "Laurence Fishburne", "character": "Morpheus"},
        ],
    },
}


def test_tmdb_mapping_matches_ods_contract():
    movie, credits = tmdb.to_ods_rows(TMDB_PAYLOAD, "2026-11-28 10:00:00")

    assert tuple(movie.keys()) == MOVIE_FIELDS
    assert movie["subject_id"] == "603"
    assert movie["release_year"] == 1999
    assert movie["duration_min"] == 136
    assert movie["genres"] == "动作|科幻"
    assert movie["directors"] == "Lana Wachowski|Lilly Wachowski"
    assert movie["actors"] == "Keanu Reeves|Laurence Fishburne"
    assert movie["imdb_id"] == "tt0133093"
    assert movie["douban_score"] == 8.2
    assert movie["score_count"] == 24500
    assert movie["cover_url"].startswith("https://image.tmdb.org/t/p/w500/")

    types = [row["credit_type"] for row in credits]
    assert types.count("director") == 2
    assert types.count("writer") == 1
    assert types.count("actor") == 2
    assert all(row["subject_id"] == "603" for row in credits)


def test_tmdb_client_requires_api_key(monkeypatch):
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    try:
        tmdb.TMDBClient(api_key="")
    except tmdb.TMDBError as exc:
        assert "TMDB_API_KEY" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("缺少 Key 时应抛 TMDBError")


def _write_csv(path, header, rows):
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def test_movielens_mapping_and_filters(tmp_path):
    _write_csv(
        tmp_path / "movies.csv",
        ["movieId", "title", "genres"],
        [
            ["1", "Toy Story (1995)", "Adventure|Animation|Children"],
            ["2", "Jumanji (1995)", "Adventure|Children|Fantasy"],
            ["3", "Rare Film (2001)", "Drama"],
        ],
    )
    _write_csv(
        tmp_path / "links.csv",
        ["movieId", "imdbId", "tmdbId"],
        [["1", "0114709", "862"], ["2", "0113497", "8844"], ["3", "", ""]],
    )
    _write_csv(
        tmp_path / "ratings.csv",
        ["userId", "movieId", "rating", "timestamp"],
        [
            ["1", "1", "4.0", "978300760"],
            ["1", "2", "5.0", "978300761"],
            ["2", "1", "3.5", "978300762"],
            ["2", "2", "1.0", "978300763"],
            ["3", "3", "5.0", "978300764"],
        ],
    )

    movies, credits, ratings, stats = movielens.load(
        tmp_path, "2026-11-28", min_ratings=2, min_user_ratings=2
    )

    # 影片 3 只有 1 条评分，被 min_ratings 过滤
    assert {row["subject_id"] for row in movies} == {"862", "8844"}
    assert credits == []
    assert stats.movies == 2
    assert stats.users == 2

    toy = next(row for row in movies if row["subject_id"] == "862")
    assert tuple(toy.keys()) == MOVIE_FIELDS
    assert toy["title"] == "Toy Story"
    assert toy["release_year"] == 1995
    assert toy["score_count"] == 2
    assert toy["douban_score"] == 7.5  # (4.0 + 3.5) / 2 * 2

    assert all(tuple(row.keys()) == RATING_FIELDS for row in ratings)
    assert len(ratings) == 4
    assert all(1 <= row["rating"] <= 5 for row in ratings)
    # 3.5 星四舍五入为 4，1.0 保持 1
    assert sorted(row["rating"] for row in ratings) == [1, 4, 4, 5]
    assert len({row["user_hash"] for row in ratings}) == 2
    assert all(len(row["user_hash"]) == 24 for row in ratings)


# ---------------- 豆瓣移动端接口 ----------------
# 以下 payload 按 2026-11 实测的 rexxar 响应结构裁剪，仅作结构夹具，
# 不参与运行时数据；运行时一律从 m.douban.com 实时抓取。

DOUBAN_PAYLOAD = {
    "id": "1292052",
    "title": "肖申克的救赎",
    "original_title": "The Shawshank Redemption",
    "year": "1994",
    # 真实接口对老片只返回重映场次，正是要防的坑
    "pubdate": ["2026-08-28(中国大陆)"],
    "type": "movie",
    "durations": ["142分钟"],
    "genres": ["剧情", "犯罪"],
    "countries": ["美国"],
    "languages": ["英语"],
    "aka": ["月黑高飞(港)", "刺激1995(台)"],
    "intro": "一场谋杀案使银行家安迪蒙冤入狱。",
    "cover_url": "https://img3.doubanio.com/view/photo/m_ratio_poster/public/p2936346968.jpg",
    "url": "https://movie.douban.com/subject/1292052/",
    "rating": {"count": 3368671, "max": 10, "value": 9.7, "details": {"5": 80.0, "4": 15.0, "3": 3.0, "2": 1.0, "1": 1.0}},
    "directors": [{"name": "弗兰克·德拉邦特"}],
    "actors": [{"name": "蒂姆·罗宾斯"}, {"name": "摩根·弗里曼"}],
}


def test_douban_mapping_matches_ods_contract():
    movie, credits = douban.to_ods_rows(DOUBAN_PAYLOAD, "2026-11-28 10:00:00")

    assert tuple(movie.keys()) == MOVIE_FIELDS
    assert movie["subject_id"] == "1292052"
    assert movie["title"] == "肖申克的救赎"
    assert movie["original_title"] == "The Shawshank Redemption"
    assert movie["release_year"] == 1994
    # pubdate 只给了 2026 年重映，与 year 差 32 年 → 必须留空，不能写入错误日期
    assert movie["release_date"] == ""
    assert movie["genres"] == "剧情|犯罪"
    assert movie["countries"] == "美国"
    assert movie["duration_min"] == 142
    assert movie["directors"] == "弗兰克·德拉邦特"
    assert movie["actors"] == "蒂姆·罗宾斯|摩根·弗里曼"
    assert movie["aka"] == "月黑高飞(港)|刺激1995(台)"
    assert movie["douban_score"] == 9.7
    assert movie["score_count"] == 3368671
    assert movie["star_dist"] == "5:80.0,4:15.0,3:3.0,2:1.0,1:1.0"
    assert movie["imdb_id"] == ""  # rexxar 不提供，保持空列以维持列序
    assert movie["cover_url"].startswith("https://img3.doubanio.com/")

    types = [row["credit_type"] for row in credits]
    assert types.count("director") == 1
    assert types.count("actor") == 2
    assert all(tuple(row.keys()) == CREDIT_FIELDS for row in credits)
    # 影人无 ID，用姓名哈希做稳定主键
    assert all(len(row["person_id"]) == 16 for row in credits)


def test_douban_release_date_kept_when_year_matches():
    payload = dict(DOUBAN_PAYLOAD, year="1998", pubdate=["1998-04-03(中国大陆)"])
    movie, _ = douban.to_ods_rows(payload, "2026-11-28 10:00:00")
    assert movie["release_year"] == 1998
    assert movie["release_date"] == "1998-04-03"


def test_douban_interests_to_ratings():
    items = [
        {"rating": {"value": 4}, "user": {"id": "1289463"}, "vote_count": 5257,
         "create_time": "2008-01-14 01:53:08", "comment": "人的生命不过是从一个洞穴通往另一个世界"},
        {"rating": {"value": 0}, "user": {"id": "999"}, "vote_count": 1},          # 未打分，跳过
        {"rating": {"value": 5}, "user": {}, "vote_count": 2},                     # 无用户 ID，跳过
        {"rating": {"value": 9}, "user": {"id": "777"}, "vote_count": 0},          # 越界星级，钳到 5
    ]
    rows = douban.interests_to_ratings(items, "1292052", "2026-11-28 10:00:00")

    assert len(rows) == 2
    assert all(tuple(row.keys()) == RATING_FIELDS for row in rows)
    assert rows[0]["subject_id"] == "1292052"
    assert rows[0]["rating"] == 4
    assert rows[0]["useful_count"] == 5257
    assert len(rows[0]["user_hash"]) == 24
    assert rows[1]["rating"] == 5
    # 同一原始用户 ID 必须稳定映射到同一 hash
    assert rows[0]["user_hash"] == hash_user_identifier("1289463")


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def test_douban_rate_limit_is_detected():
    limited = _FakeResponse({"request": "GET /v2/movie/1", "msg": "subject_ip_rate_limit", "code": 1309})
    assert douban.DoubanClient._is_rate_limited(limited) is True

    normal = _FakeResponse({"msg": "not_found", "code": 1000})
    assert douban.DoubanClient._is_rate_limited(normal) is False


def test_douban_error_hierarchy():
    # 限流是普通错误的一类，便于上层"先救急再降级"
    assert issubclass(douban.DoubanRateLimited, douban.DoubanError)
