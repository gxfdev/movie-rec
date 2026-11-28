"""推荐模型单元测试。

说明：本文件内的 movies/ratings 是**算法逻辑的最小夹具**，
只用于验证矩阵构建、召回、打散与评估函数的正确性，
不参与任何运行时数据；线上数据全部来自 TMDB / MovieLens。
"""

from rec.features import Dataset, build_content_tokens, build_matrix, hot_scores
from rec.model import (
    ContentModel,
    ItemCFModel,
    RecParams,
    evaluate,
    recommend_all,
    similar_items,
)


def make_dataset() -> Dataset:
    genres = ["剧情", "喜剧", "科幻", "犯罪", "爱情"]
    movies = {}
    for index in range(1, 8):
        subject_id = str(1000000 + index)
        movies[subject_id] = {
            "subject_id": subject_id,
            "title": f"影片{index}",
            "year": 2000 + index,
            "genres": [genres[index % len(genres)], genres[(index + 1) % len(genres)]],
            "directors": [f"导演{index % 3}"],
            "actors": [f"演员{index}", f"演员{index + 1}"],
            "rating": 8.0,
            "rating_count": 1000 + index * 100,
        }
    ratings = []
    for user_index in range(1, 5):
        for offset in range(3):
            ratings.append((f"user{user_index}", str(1000000 + user_index + offset), 3 + offset))
    return Dataset(movies=movies, ratings=ratings, source="test", users=[f"user{i}" for i in range(1, 5)])


def test_recommendation_pipeline():
    dataset = make_dataset()
    matrix, user_ids, item_ids, _, _ = build_matrix(dataset)
    cf = ItemCFModel(topk=3, min_co_rating=1).fit(matrix)
    content = ContentModel(topk=3).fit(build_content_tokens(dataset))
    hot = hot_scores(dataset)
    params = RecParams(topn=3, min_ratings_for_cf=2)

    recs = recommend_all(matrix, user_ids, item_ids, dataset.movies, cf, content, hot, params=params)
    assert len(recs) == len(user_ids) * 3
    for user in user_ids:
        user_items = [subject for u, subject, _, _, _ in recs if u == user]
        assert len(user_items) == 3
        assert len(set(user_items)) == 3
        seen = {subject for u, subject, _ in dataset.ratings if u == user}
        assert not set(user_items) & seen

    similar = similar_items(matrix, item_ids, dataset.movies, cf, content, topn=2)
    for source, target, similarity, rank, algo in similar:
        assert source != target
        assert similarity >= 0
        assert rank in (1, 2)
        assert algo in {"itemcf", "content"}

    metrics = evaluate(matrix, user_ids, item_ids, dataset.movies, cf, content, hot, recs, max_users=4)
    assert 0 <= metrics["HitRate@10"] <= 1
    assert 0 <= metrics["NDCG@10"] <= 1
    assert 0 <= metrics["Coverage"] <= 1
