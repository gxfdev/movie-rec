"""豆瓣两段式采集的增量策略。

榜单卡片段必须永远全量重采——首页名次、评价人数、海报都靠它每天跟着豆瓣走；
`douban_seen.txt` 只用来让「详情 + 短评」这个慢阶段轮换，不重复抓同一批片。
"""

import pytest

from datasource import douban, sync


def _card(subject_id: str, count: int) -> dict:
    return {
        "id": subject_id,
        "type": "movie",
        "title": f"影片{subject_id}",
        "year": "2024",
        "card_subtitle": "2024 / 中国大陆 / 剧情",
        "rating": {"count": count, "star_count": 40},
        "cover_url": f"https://example.com/{subject_id}.jpg",
    }


class _Appender:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def write(self, rows: list[dict]) -> None:
        self.rows.extend(rows)

    def flush(self) -> None:
        return None


class _FakeClient:
    def __init__(self, cards: list[tuple[str, int, dict]]) -> None:
        self.cards = cards
        self.blocked_kinds: set[str] = set()
        self.detail_calls: list[str] = []
        self.interest_calls: list[str] = []

    def iter_collection_cards(self, collections, limit=0, exclude=None, max_pages=12):
        # (榜单名, 名次, 影片ID)：不去重；同一部片挂在多个榜时每个榜各记一条
        memberships = [(name, rank, card["id"]) for name, rank, card in self.cards]
        return self.cards, memberships

    def subject(self, subject_id: str) -> dict:
        self.detail_calls.append(subject_id)
        raise douban.DoubanError("详情接口不可用")

    def interests(self, subject_id: str, start: int = 0, count: int = 50) -> dict:
        self.interest_calls.append(subject_id)
        return {"interests": [] if start else [{"comment": "好看", "rating": 5}]}


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(douban, "state_dir", lambda: str(tmp_path))
    monkeypatch.setattr(douban, "now_text", lambda: "2026-11-28 12:00:00")
    monkeypatch.setattr(
        douban, "interests_to_ratings", lambda items, sid, ts: [{"subject_id": sid}] * len(items)
    )
    monkeypatch.delenv("DOUBAN_SKIP_SEEN", raising=False)


def _run(client, detail_limit: int) -> tuple[dict[str, _Appender], dict[str, int]]:
    appenders = {name: _Appender() for name in ("movie", "movie_credit", "user_rating", "chart")}
    counts = sync._collect_douban(
        client,
        limit=100,
        interest_pages=1,
        crawl_time="2026-11-28 12:00:00",
        collections=("movie_real_time_hotest",),
        appenders=appenders,
        detail_limit=detail_limit,
    )
    return appenders, dict(zip(("movie", "credit", "rating", "chart"), counts))


def test_cards_are_full_snapshot_even_when_everything_is_seen(sandbox):
    douban.mark_seen(["1", "2", "3"])
    client = _FakeClient([("movie_real_time_hotest", rank, _card(str(rank), 100 - rank)) for rank in (1, 2, 3)])

    appenders, counts = _run(client, detail_limit=0)

    assert counts["movie"] == 3, "已采过的影片也必须重新落卡片行，否则海报和名次永远补不上"
    assert counts["chart"] == 3
    assert [row["rank_no"] for row in appenders["chart"].rows] == [1, 2, 3]
    assert client.interest_calls == [], "detail_limit=0 时不应抓短评"
    assert douban.load_seen() == {"1", "2", "3"}


def test_detail_stage_skips_movies_already_fetched(sandbox):
    douban.mark_seen(["1"])  # 最热门的那部已经抓过短评
    client = _FakeClient([("movie_real_time_hotest", rank, _card(str(rank), 100 - rank)) for rank in (1, 2, 3)])

    appenders, counts = _run(client, detail_limit=2)

    assert client.interest_calls == ["2", "3"], "补过的不再补，名额让给下一批"
    assert counts["rating"] == 2
    assert douban.load_seen() == {"1", "2", "3"}, "已完成的影片要登记下来"


def test_detail_stage_starts_over_once_everything_is_fetched(sandbox):
    douban.mark_seen(["1", "2", "3"])
    client = _FakeClient([("movie_real_time_hotest", rank, _card(str(rank), 100 - rank)) for rank in (1, 2, 3)])

    _appenders, counts = _run(client, detail_limit=2)

    assert client.interest_calls == ["1", "2"], "全部补过后清空状态，从评价人数最高的重新轮换"
    assert douban.load_seen() == {"1", "2"}


class _ChartStub:
    """只实现 iter_collection_cards 依赖的最小接口。"""

    MAX_PAGE = douban.DoubanClient.MAX_PAGE

    @staticmethod
    def collection_items(name: str, start: int = 0, count: int = 50):
        items = [
            {"id": "101", "type": "movie", "title": "甲"},
            {"id": "102", "type": "movie", "title": "乙"},
            {"id": "103", "type": "movie", "title": "丙"},
        ]
        return {"subject_collection_items": items[start:], "total": 3}


def test_chart_membership_survives_cross_chart_duplicates(sandbox):
    cards, memberships = douban.DoubanClient.iter_collection_cards(
        _ChartStub(), ("movie_real_time_hotest", "movie_hot_gaia")
    )

    assert len(cards) == 3, "影片记录只建一次"
    ids_realtime = {sid for key, _rank, sid in memberships if key == "movie_real_time_hotest"}
    ids_hot = {sid for key, _rank, sid in memberships if key == "movie_hot_gaia"}
    assert ids_realtime == ids_hot == {"101", "102", "103"}, "每个榜的完整名次都必须记录"
    assert len(memberships) == 6
