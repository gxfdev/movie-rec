"""ItemCF / 内容相似 / 热度融合与打散。

纯计算模块：不访问数据库，便于单元测试。
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable

import numpy as np
from scipy.sparse import csr_matrix, issparse
from sklearn.feature_extraction.text import TfidfVectorizer

from common.config import cfg

logger = logging.getLogger(__name__)


def topk_sparse(matrix: csr_matrix, k: int, min_value: float = 0.0) -> csr_matrix:
    """按行保留 top-k 非零值，构造新的稀疏矩阵。"""
    matrix = matrix.tocsr().astype(np.float32)
    n_rows, n_cols = matrix.shape
    if n_rows == 0 or n_cols == 0 or k <= 0:
        return csr_matrix((n_rows, n_cols), dtype=np.float32)
    k = min(int(k), n_cols)
    rows_out: list[np.ndarray] = []
    cols_out: list[np.ndarray] = []
    vals_out: list[np.ndarray] = []
    block_size = 256
    for start in range(0, n_rows, block_size):
        end = min(start + block_size, n_rows)
        block = matrix[start:end].toarray()
        for local in range(block.shape[0]):
            global_row = start + local
            if global_row < n_cols:
                block[local, global_row] = 0.0
        if min_value > 0:
            block[block < min_value] = 0.0
        idx = np.argpartition(-block, kth=k - 1, axis=1)[:, :k]
        vals = np.take_along_axis(block, idx, axis=1)
        mask = vals > 0
        if not np.any(mask):
            continue
        row_ids = np.repeat(np.arange(start, end, dtype=np.int32), mask.sum(axis=1))
        rows_out.append(row_ids)
        cols_out.append(idx[mask].astype(np.int32))
        vals_out.append(vals[mask].astype(np.float32))
    if not rows_out:
        return csr_matrix((n_rows, n_cols), dtype=np.float32)
    result = csr_matrix(
        (np.concatenate(vals_out), (np.concatenate(rows_out), np.concatenate(cols_out))),
        shape=(n_rows, n_cols),
        dtype=np.float32,
    )
    result.sum_duplicates()
    return result


class ItemCFModel:
    def __init__(self, topk: int = 50, min_co_rating: int = 5) -> None:
        self.topk = topk
        self.min_co_rating = min_co_rating
        self.similarity = csr_matrix((0, 0), dtype=np.float32)

    def fit(self, matrix: csr_matrix) -> "ItemCFModel":
        n_items = matrix.shape[1]
        if n_items == 0:
            self.similarity = csr_matrix((0, 0), dtype=np.float32)
            return self
        binary = (matrix > 0).astype(np.float32)
        co = (binary.T @ binary).tocsr()
        norms = np.sqrt(np.asarray(matrix.multiply(matrix).sum(axis=0)).ravel()).astype(np.float32)
        norms[norms == 0] = 1.0
        normalized = matrix.multiply(1.0 / norms)
        similarity = (normalized.T @ normalized).tocsr()
        mask = co >= float(self.min_co_rating)
        similarity = similarity.multiply(mask).tocsr()
        similarity.setdiag(0)
        similarity.eliminate_zeros()
        self.similarity = topk_sparse(similarity, self.topk)
        logger.info(
            "itemcf similarity built items=%s nnz=%s topk=%s min_co=%s",
            n_items,
            self.similarity.nnz,
            self.topk,
            self.min_co_rating,
        )
        return self

    def user_scores(self, matrix: csr_matrix) -> csr_matrix:
        if matrix.shape[1] == 0 or self.similarity.shape[0] == 0:
            return csr_matrix((matrix.shape[0], matrix.shape[1]), dtype=np.float32)
        return (matrix @ self.similarity).tocsr()


class ContentModel:
    def __init__(self, topk: int = 50, max_features: int = 20000) -> None:
        self.topk = topk
        self.max_features = max_features
        self.similarity = csr_matrix((0, 0), dtype=np.float32)

    def fit(self, tokens: list[str]) -> "ContentModel":
        n_items = len(tokens)
        if n_items == 0 or not any(token.strip() for token in tokens):
            self.similarity = csr_matrix((n_items, n_items), dtype=np.float32)
            return self
        vectorizer = TfidfVectorizer(
            tokenizer=str.split,
            token_pattern=None,
            lowercase=False,
            max_features=self.max_features,
            dtype=np.float32,
            norm="l2",
        )
        tfidf = vectorizer.fit_transform(tokens)
        similarity = (tfidf @ tfidf.T).tocsr()
        similarity.setdiag(0)
        similarity.eliminate_zeros()
        self.similarity = topk_sparse(similarity, self.topk)
        logger.info(
            "content similarity built items=%s vocab=%s nnz=%s",
            n_items,
            len(vectorizer.vocabulary_),
            self.similarity.nnz,
        )
        return self

    def user_scores(self, matrix: csr_matrix) -> csr_matrix:
        if matrix.shape[1] == 0 or self.similarity.shape[0] == 0:
            return csr_matrix((matrix.shape[0], matrix.shape[1]), dtype=np.float32)
        return (matrix @ self.similarity).tocsr()


def minmax_row(values: np.ndarray) -> np.ndarray:
    values = np.asarray(values, dtype=np.float32)
    if values.size == 0:
        return values
    low = float(np.min(values))
    high = float(np.max(values))
    if high <= low or high <= 0:
        return np.zeros_like(values)
    return (values - low) / (high - low)


def normalize_hot(values: np.ndarray) -> np.ndarray:
    return minmax_row(values)


def diversify(
    candidates: Iterable[int],
    scores: np.ndarray,
    movies: dict[str, dict[str, Any]],
    item_ids: list[str],
    topn: int,
    genre_cap: int = 3,
    director_cap: int = 1,
) -> list[int]:
    selected: list[int] = []
    skipped: list[int] = []
    genre_counts: Counter[str] = Counter()
    directors: set[str] = set()
    used: set[int] = set()

    for idx in candidates:
        if idx in used:
            continue
        if len(selected) >= topn:
            break
        movie = movies.get(item_ids[idx], {})
        genres = movie.get("genres") or []
        primary_genre = genres[0] if genres else ""
        director = (movie.get("directors") or [""])[0]
        if len(selected) < 10:
            if primary_genre and genre_counts[primary_genre] >= genre_cap:
                skipped.append(idx)
                continue
            if director and director in directors and director_cap <= 1:
                skipped.append(idx)
                continue
        selected.append(idx)
        used.add(idx)
        if primary_genre:
            genre_counts[primary_genre] += 1
        if director:
            directors.add(director)

    if len(selected) < topn:
        for idx in skipped + list(candidates):
            if len(selected) >= topn:
                break
            if idx not in used:
                selected.append(idx)
                used.add(idx)
    return selected[:topn]


def _reason_for_index(
    parts: tuple[np.ndarray, np.ndarray, np.ndarray],
    index: int,
    cold: bool,
) -> str:
    if cold:
        return "cold"
    values = [float(part[index]) for part in parts]
    if max(values) <= 0:
        return "hot"
    return ("cf", "content", "hot")[int(np.argmax(values))]


@dataclass
class RecParams:
    topn: int = 20
    min_ratings_for_cf: int = 5
    w_cf: float = 0.60
    w_content: float = 0.30
    w_hot: float = 0.10
    genre_cap: int = 3
    director_cap: int = 1
    batch_size: int = 128

    @classmethod
    def from_config(cls) -> "RecParams":
        return cls(
            topn=int(cfg("rec.topn_output", 20)),
            min_ratings_for_cf=int(cfg("rec.min_ratings_for_cf", 5)),
            w_cf=float(cfg("rec.w_cf", 0.60)),
            w_content=float(cfg("rec.w_content", 0.30)),
            w_hot=float(cfg("rec.w_hot", 0.10)),
            genre_cap=int(cfg("rec.genre_cap_in_top10", 3)),
            director_cap=int(cfg("rec.director_cap_in_top10", 1)),
        )


def recommend_all(
    matrix: csr_matrix,
    user_ids: list[str],
    item_ids: list[str],
    movies: dict[str, dict[str, Any]],
    cf_model: ItemCFModel,
    content_model: ContentModel,
    hot: np.ndarray,
    params: RecParams | None = None,
) -> list[tuple[str, str, float, int, str]]:
    params = params or RecParams.from_config()
    n_users, n_items = matrix.shape
    if n_users == 0 or n_items == 0:
        return []
    hot_norm = normalize_hot(hot)
    cf_scores = cf_model.user_scores(matrix)
    content_scores = content_model.user_scores(matrix)
    recommendations: list[tuple[str, str, float, int, str]] = []
    hot_order = np.argsort(-hot_norm)

    for start in range(0, n_users, params.batch_size):
        end = min(start + params.batch_size, n_users)
        cf_batch = cf_scores[start:end].toarray()
        content_batch = content_scores[start:end].toarray()
        for local, user_idx in enumerate(range(start, end)):
            seen = matrix[user_idx].indices
            rating_count = len(seen)
            cf_row = cf_batch[local]
            content_row = content_batch[local]
            cold = rating_count < params.min_ratings_for_cf

            if cold:
                content_norm = minmax_row(content_row)
                if rating_count > 0:
                    final = 0.60 * hot_norm + 0.40 * content_norm
                else:
                    final = hot_norm.copy()
                parts = (np.zeros_like(final), 0.40 * content_norm, 0.60 * hot_norm)
            else:
                cf_norm = minmax_row(cf_row)
                content_norm = minmax_row(content_row)
                cf_part = params.w_cf * cf_norm
                content_part = params.w_content * content_norm
                hot_part = params.w_hot * 0.5 * hot_norm
                final = cf_part + content_part + hot_part
                parts = (cf_part, content_part, hot_part)

            final = final.astype(np.float32).copy()
            if len(seen):
                final[seen] = -1.0
            candidate_k = min(n_items, max(params.topn * 10, 200))
            if candidate_k <= 0:
                continue
            top_idx = np.argpartition(-final, kth=candidate_k - 1)[:candidate_k]
            top_idx = top_idx[final[top_idx] > -0.5]
            top_idx = top_idx[np.argsort(-final[top_idx])]
            selected = diversify(
                top_idx.tolist(),
                final,
                movies,
                item_ids,
                params.topn,
                genre_cap=params.genre_cap,
                director_cap=params.director_cap,
            )

            # 兜底：候选不足时用热度榜补齐，先排除已看，再允许极端情况下重复历史
            if len(selected) < params.topn:
                for idx in hot_order:
                    if len(selected) >= params.topn:
                        break
                    if int(idx) not in selected and final[int(idx)] > -0.5:
                        selected.append(int(idx))
            if len(selected) < params.topn:
                for idx in hot_order:
                    if len(selected) >= params.topn:
                        break
                    if int(idx) not in selected:
                        selected.append(int(idx))

            for rank, idx in enumerate(selected[: params.topn], start=1):
                score = float(final[idx]) if final[idx] > -0.5 else float(hot_norm[idx])
                reason = _reason_for_index(parts, idx, cold)
                recommendations.append(
                    (
                        user_ids[user_idx],
                        item_ids[idx],
                        round(max(score, 0.0), 6),
                        rank,
                        reason,
                    )
                )
    return recommendations


def similar_items(
    matrix: csr_matrix,
    item_ids: list[str],
    movies: dict[str, dict[str, Any]],
    cf_model: ItemCFModel,
    content_model: ContentModel,
    topn: int = 20,
) -> list[tuple[str, str, float, int, str]]:
    n_items = len(item_ids)
    if n_items == 0:
        return []
    cf_sim = cf_model.similarity
    content_sim = content_model.similarity
    combined = (cf_sim * 0.7 + content_sim * 0.3).tocsr()
    results: list[tuple[str, str, float, int, str]] = []
    block_size = 256
    for start in range(0, n_items, block_size):
        end = min(start + block_size, n_items)
        block = combined[start:end].toarray()
        for local, source_idx in enumerate(range(start, end)):
            source_id = item_ids[source_idx]
            source = movies.get(source_id, {})
            source_genres = set(source.get("genres") or [])
            source_dirs = set(source.get("directors") or [])
            row = block[local]
            row[source_idx] = 0.0
            candidate_k = min(n_items, max(topn * 8, 80))
            top_idx = np.argpartition(-row, kth=candidate_k - 1)[:candidate_k]
            top_idx = top_idx[row[top_idx] > 0]
            top_idx = top_idx[np.argsort(-row[top_idx])]

            selected: list[int] = []
            for idx in top_idx:
                candidate = movies.get(item_ids[int(idx)], {})
                overlap = bool(source_genres & set(candidate.get("genres") or [])) or bool(
                    source_dirs & set(candidate.get("directors") or [])
                )
                if overlap:
                    selected.append(int(idx))
                if len(selected) >= topn:
                    break
            if len(selected) < topn:
                for idx in top_idx:
                    if int(idx) not in selected:
                        selected.append(int(idx))
                    if len(selected) >= topn:
                        break

            for rank, idx in enumerate(selected[:topn], start=1):
                similarity = float(row[idx])
                cf_value = float(cf_sim[source_idx, idx]) if cf_sim.shape[0] else 0.0
                content_value = float(content_sim[source_idx, idx]) if content_sim.shape[0] else 0.0
                algo = "itemcf" if cf_value >= content_value else "content"
                results.append(
                    (
                        source_id,
                        item_ids[idx],
                        round(similarity, 6),
                        rank,
                        algo,
                    )
                )
    return results


def evaluate(
    matrix: csr_matrix,
    user_ids: list[str],
    item_ids: list[str],
    movies: dict[str, dict[str, Any]],
    cf_model: ItemCFModel,
    content_model: ContentModel,
    hot: np.ndarray,
    recommendations: list[tuple[str, str, float, int, str]],
    max_users: int = 1000,
    seed: int = 42,
) -> dict[str, float]:
    rng = np.random.default_rng(seed)
    hot_norm = normalize_hot(hot)
    rows_with_enough = [idx for idx in range(matrix.shape[0]) if matrix[idx].nnz >= 5]
    if not rows_with_enough:
        return {
            "HitRate@10": 0.0,
            "NDCG@10": 0.0,
            "Coverage": 0.0,
            "Novelty": 0.0,
            "baseline_HitRate@10": 0.0,
        }
    sample = rows_with_enough
    if len(sample) > max_users:
        sample = list(rng.choice(sample, size=max_users, replace=False))

    cf_scores = cf_model.user_scores(matrix)
    content_scores = content_model.user_scores(matrix)
    hits = 0.0
    ndcg = 0.0
    baseline_hits = 0.0
    for user_idx in sample:
        row = matrix[user_idx]
        seen = row.indices
        if len(seen) == 0:
            continue
        held = int(rng.choice(seen))
        train = row.copy()
        train[0, held] = 0
        train.eliminate_zeros()
        cf = (train @ cf_model.similarity).toarray().ravel()
        content = (train @ content_model.similarity).toarray().ravel()
        final = (
            0.60 * minmax_row(cf)
            + 0.30 * minmax_row(content)
            + 0.10 * 0.5 * hot_norm
        )
        allowed = np.zeros(matrix.shape[1], dtype=bool)
        allowed[seen] = False
        allowed[held] = True
        final[~allowed] = -1.0
        k = min(10, matrix.shape[1])
        top = np.argpartition(-final, kth=k - 1)[:k]
        top = top[np.argsort(-final[top])]
        if held in top:
            rank = int(np.where(top == held)[0][0]) + 1
            hits += 1.0
            ndcg += 1.0 / math.log2(rank + 1)

        baseline = hot_norm.copy()
        baseline[seen] = -1.0
        baseline[held] = -1.0
        base_top = np.argpartition(-baseline, kth=k - 1)[:k]
        if held in base_top:
            baseline_hits += 1.0

    total = max(1, len(sample))
    hit_rate = hits / total
    baseline_hit_rate = baseline_hits / total
    ndcg_value = ndcg / total

    unique_items = {subject_id for _, subject_id, _, _, _ in recommendations}
    coverage = len(unique_items) / max(1, len(item_ids))

    total_ratings = sum(max(0, int(movie.get("rating_count") or 0)) for movie in movies.values())
    novelty_values: list[float] = []
    for _, subject_id, _, _, _ in recommendations:
        count = max(0, int(movies.get(subject_id, {}).get("rating_count") or 0))
        popularity = count / total_ratings if total_ratings else 0.0
        novelty_values.append(-math.log2(max(popularity, 1e-9)))
    novelty = float(np.mean(novelty_values)) if novelty_values else 0.0

    return {
        "HitRate@10": round(hit_rate, 4),
        "NDCG@10": round(ndcg_value, 4),
        "Coverage": round(coverage, 4),
        "Novelty": round(novelty, 4),
        "baseline_HitRate@10": round(baseline_hit_rate, 4),
    }
