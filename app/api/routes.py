from __future__ import annotations

import re
import secrets
import time
from typing import Any

import pymysql
from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from api import services
from api.errors import APIError, envelope
from api.metrics import CACHE_HITS, FALLBACKS, FEEDBACK
from api.schemas import FeedbackIn, LoginIn, RegisterIn
from common import hive, mysql
from common.config import cfg
from common.logging import get_trace_id, get_logger
from common.redis_client import ping as redis_ping
from common.security import (
    create_token,
    decode_token,
    hash_password,
    is_valid_user_id,
    make_user_id,
    random_user_id,
    verify_password,
)

router = APIRouter(prefix="/api/v1")
logger = get_logger("api.routes", component="api")
bearer = HTTPBearer(auto_error=False)


def _subject_id(value: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned or len(cleaned) > 32 or not all(c.isalnum() or c in "-_" for c in cleaned):
        raise APIError(40001, "subject_id 格式非法", 400)
    return cleaned


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict[str, Any]:
    if credentials is None:
        raise APIError(40101, "缺少 Bearer Token", 401)
    try:
        payload = decode_token(credentials.credentials)
    except Exception:
        raise APIError(40101, "JWT 无效或已过期", 401) from None
    user_id = str(payload.get("sub") or "")
    if not is_valid_user_id(user_id):
        raise APIError(40101, "JWT 中的 user_id 非法", 401)
    return payload


# ---------------- 认证 ----------------
@router.post("/auth/register")
def register(body: RegisterIn) -> dict[str, Any]:
    if mysql.query_one("SELECT id FROM app_user WHERE username=%s", (body.username,)):
        raise APIError(40001, "用户名已存在", 400)
    user_id = make_user_id(body.username)
    if mysql.query_one("SELECT id FROM app_user WHERE user_id=%s", (user_id,)):
        user_id = random_user_id()
    password_hash, salt = hash_password(body.password)
    try:
        mysql.insert(
            "INSERT INTO app_user (user_id, username, password_hash, salt) VALUES (%s,%s,%s,%s)",
            (user_id, body.username, password_hash, salt),
        )
    except pymysql.err.IntegrityError:
        raise APIError(40001, "用户名已存在", 400) from None
    token = create_token(user_id, body.username)
    return envelope({"token": token, "user_id": user_id, "username": body.username})


@router.post("/auth/login")
def login(body: LoginIn) -> dict[str, Any]:
    row = mysql.query_one(
        "SELECT user_id, username, password_hash, salt FROM app_user WHERE username=%s",
        (body.username,),
    )
    if not row or not verify_password(body.password, row["password_hash"], row["salt"]):
        raise APIError(40101, "用户名或密码错误", 401)
    token = create_token(str(row["user_id"]), str(row["username"]))
    return envelope({"token": token, "user_id": row["user_id"], "username": row["username"]})


@router.post("/auth/guest")
def guest() -> dict[str, Any]:
    for _ in range(3):
        user_id = random_user_id()
        username = f"guest_{user_id[:10]}"
        password_hash, salt = hash_password(secrets.token_urlsafe(16))
        try:
            mysql.insert(
                "INSERT INTO app_user (user_id, username, password_hash, salt) VALUES (%s,%s,%s,%s)",
                (user_id, username, password_hash, salt),
            )
            token = create_token(user_id, username)
            return envelope({"token": token, "user_id": user_id, "username": username, "guest": True})
        except pymysql.err.IntegrityError:
            continue
    raise APIError(50001, "生成游客账号失败，请重试", 500)


@router.get("/auth/me")
def me(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    row = mysql.query_one(
        "SELECT user_id, username, created_at FROM app_user WHERE user_id=%s",
        (user["sub"],),
    )
    if not row:
        raise APIError(40101, "用户不存在", 401)
    return envelope(row)


@router.get("/me/behaviors")
def my_behaviors(
    limit: int = Query(60, ge=1, le=200),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    return envelope({"items": services.list_behaviors(str(user["sub"]), limit)})


# ---------------- 推荐 ----------------
@router.get("/recommend")
def recommend(
    user_id: str = Query(..., description="24 位十六进制用户标识"),
    size: int = Query(10, ge=1, le=100),
    algo: str = Query("hybrid", description="hybrid / cf / content / hot"),
    exclude_seen: bool = Query(True, description="是否过滤已收藏/已评分影片"),
) -> dict[str, Any]:
    if not is_valid_user_id(user_id):
        raise APIError(40001, "user_id 必须为 16-32 位十六进制", 400)
    algo = (algo or "hybrid").lower()
    if algo not in {"hybrid", "cf", "content", "hot"}:
        raise APIError(40001, "algo 只支持 hybrid/cf/content/hot", 400)
    max_size = int(cfg("api.max_size", 50))
    size = max(1, min(size, max_size))
    algo_version = str(cfg("rec.algo_version", "hybrid-v1.2"))

    if algo == "hot":
        items = services.get_hot(size)
        return envelope(
            {
                "user_id": user_id,
                "algo_version": algo_version,
                "source": "hot",
                "items": _rank(items[:size], "hot"),
            }
        )

    rec = services.get_user_recs(user_id)
    source = rec["source"] if rec else "hot"
    if rec:
        algo_version = rec["algo_version"]
        if source == "cache":
            CACHE_HITS.labels(kind="user").inc()
    else:
        FALLBACKS.labels(source="hot").inc()

    candidate_items = rec["items"] if rec else []
    if algo != "hybrid":
        candidate_items = [item for item in candidate_items if item.get("reason") == algo]
    if rec is None:
        candidate_items = []

    seen = services.get_seen_ids(user_id) if exclude_seen else set()
    result: list[dict[str, Any]] = []
    used: set[str] = set()
    for item in candidate_items:
        subject_id = str(item["subject_id"])
        if subject_id in used or (exclude_seen and subject_id in seen):
            continue
        result.append(dict(item))
        used.add(subject_id)
        if len(result) >= size:
            break

    # 不足时用热度榜补位；冷启动用户所有补位项 reason=cold
    if len(result) < size:
        fill_reason = "cold" if rec is None else "hot"
        for item in services.get_hot(max(size * 3, 30)):
            subject_id = str(item["subject_id"])
            if subject_id in used or (exclude_seen and subject_id in seen):
                continue
            copy = dict(item)
            copy["reason"] = fill_reason
            result.append(copy)
            used.add(subject_id)
            if len(result) >= size:
                break

    if not result:
        raise APIError(50302, "推荐结果尚未生成，请先运行 ETL 与推荐任务", 503)

    return envelope(
        {
            "user_id": user_id,
            "algo_version": algo_version,
            "source": source,
            "items": _rank(result[:size], "cold" if rec is None else "hot"),
        }
    )


def _rank(items: list[dict[str, Any]], fallback_reason: str) -> list[dict[str, Any]]:
    ranked = []
    for index, item in enumerate(items, start=1):
        copy = dict(item)
        copy["rank"] = index
        copy.setdefault("reason", fallback_reason)
        ranked.append(copy)
    return ranked


# ---------------- 影片 ----------------
@router.get("/movies/search")
def search_movies(
    q: str | None = Query(None, max_length=100),
    genre: str | None = Query(None, max_length=32),
    year_from: int | None = Query(None, ge=1900, le=2035),
    year_to: int | None = Query(None, ge=1900, le=2035),
    min_score: float | None = Query(None, ge=0, le=10),
    sort: str = Query("score", description="score / hot / new / rating"),
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    has_cover: int = Query(0, ge=0, le=1, description="1 表示只返回有海报的影片"),
) -> dict[str, Any]:
    if year_from and year_to and year_from > year_to:
        raise APIError(40001, "year_from 不能大于 year_to", 400)
    if sort not in {"score", "hot", "new", "rating"}:
        raise APIError(40001, "sort 只支持 score/hot/new/rating", 400)
    return envelope(
        services.search_movies(
            q=q,
            genre=genre,
            year_from=year_from,
            year_to=year_to,
            min_score=min_score,
            page=page,
            size=size,
            sort=sort,
            has_cover=bool(has_cover),
        )
    )


@router.get("/genres")
def genres(limit: int = Query(14, ge=1, le=40)) -> dict[str, Any]:
    return envelope({"items": services.genre_stats(limit)})


@router.get("/movies/{subject_id}")
def movie_detail(subject_id: str) -> dict[str, Any]:
    subject_id = _subject_id(subject_id)
    movie = services.get_movie(subject_id)
    if not movie:
        raise APIError(40401, "影片不存在", 404)
    payload = dict(movie)
    payload["similar"] = services.get_similar(subject_id, 6)
    payload["reviews"] = services.get_reviews(subject_id, 6)
    return envelope(payload)


@router.get("/movies/{subject_id}/similar")
def similar_movies(
    subject_id: str,
    size: int = Query(10, ge=1, le=50),
) -> dict[str, Any]:
    subject_id = _subject_id(subject_id)
    if not services.get_movie(subject_id):
        raise APIError(40401, "影片不存在", 404)
    return envelope(
        {
            "subject_id": subject_id,
            "items": _rank(services.get_similar(subject_id, size), "content"),
        }
    )


@router.get("/chart")
def chart(
    key: str = Query("movie_real_time_hotest", max_length=48, description="豆瓣榜单标识"),
    size: int = Query(10, ge=1, le=50),
) -> dict[str, Any]:
    if not re.fullmatch(r"[a-z0-9_]{1,48}", key):
        raise APIError(40001, "榜单标识非法", 400)
    return envelope(services.get_chart(key, size))


@router.get("/hot")
def hot(size: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    return envelope({"items": _rank(services.get_hot(size), "hot")})


@router.post("/feedback")
def feedback(
    body: FeedbackIn,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    if str(user.get("sub")) != body.user_id:
        raise APIError(40101, "Token 与 user_id 不匹配", 401)
    subject_id = _subject_id(body.subject_id)
    if not services.get_movie(subject_id):
        raise APIError(40401, "影片不存在", 404)
    if body.action == "rate" and not 1 <= body.value <= 5:
        raise APIError(40001, "rate 的 value 必须在 1-5", 400)
    services.save_behavior(body.user_id, subject_id, body.action, body.value)
    FEEDBACK.labels(action=body.action).inc()
    return envelope(
        {
            "user_id": body.user_id,
            "subject_id": subject_id,
            "action": body.action,
            "value": body.value,
            "applied": True,
        }
    )


# ---------------- 运维/可观测 ----------------
@router.get("/stats")
def stats() -> dict[str, Any]:
    return envelope(services.get_stats())


@router.get("/tasks")
def tasks(limit: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    return envelope({"items": services.get_tasks(limit)})


@router.get("/eval/latest")
def eval_latest() -> dict[str, Any]:
    return envelope(services.get_eval_latest())


@router.get("/health")
def health() -> JSONResponse:
    components: dict[str, Any] = {}

    start = time.perf_counter()
    try:
        mysql_ok = mysql.ping()
    except Exception:
        mysql_ok = False
    components["mysql"] = {
        "status": "up" if mysql_ok else "down",
        "latency_ms": round((time.perf_counter() - start) * 1000, 2),
    }

    start = time.perf_counter()
    redis_ok = redis_ping()
    components["redis"] = {
        "status": "up" if redis_ok else "down",
        "latency_ms": round((time.perf_counter() - start) * 1000, 2),
    }

    start = time.perf_counter()
    try:
        hive_ok = hive.is_available(timeout=2.0)
    except Exception:
        hive_ok = False
    components["hive"] = {
        "status": "up" if hive_ok else "down",
        "latency_ms": round((time.perf_counter() - start) * 1000, 2),
    }

    healthy = mysql_ok and redis_ok and hive_ok
    payload = envelope(
        {
            "status": "ok" if healthy else "degraded",
            "service": "movierec-api",
            "components": components,
            "trace_id": get_trace_id(),
        },
        code=0 if healthy else 50301,
        message="ok" if healthy else "dependency unavailable",
    )
    return JSONResponse(status_code=200 if healthy else 503, content=payload)
