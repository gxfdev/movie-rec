from __future__ import annotations

import secrets
import time

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import make_asgi_app

from api.errors import APIError, envelope
from api.images import router as image_router
from api.metrics import REQUEST_COUNT, REQUEST_LATENCY
from api.routes import router
from common.config import app_env, cfg
from common.logging import get_logger, get_trace_id, set_trace_id
from common.redis_client import incr_with_ttl

logger = get_logger("api.main", component="api")

app = FastAPI(
    title="MovieRec API",
    description="基于 Hadoop + Hive 的电影推荐系统 REST API",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)
app.include_router(image_router)
app.mount("/metrics", make_asgi_app())


@app.middleware("http")
async def observability_middleware(request: Request, call_next):
    trace_id = request.headers.get("X-Request-ID") or secrets.token_hex(8)
    set_trace_id(trace_id)
    path = request.url.path

    # 单 IP 限流：仅作用于 /api/v1，健康检查与指标端点除外
    if path.startswith("/api/v1/") and path != "/api/v1/health":
        client_ip = request.headers.get("X-Real-IP") or (
            request.client.host if request.client else "unknown"
        )
        limit = int(cfg("api.rate_limit_per_minute", 60))
        count = incr_with_ttl(f"rl:{client_ip}", 60)
        if count is not None and count > limit:
            payload = envelope(None, 42901, "请求过于频繁，请稍后重试")
            return JSONResponse(
                status_code=429,
                content=payload,
                headers={"Retry-After": "60", "X-Trace-Id": trace_id},
            )

    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        elapsed = time.perf_counter() - start
        route = request.scope.get("route")
        label = getattr(route, "path", path)
        REQUEST_COUNT.labels(request.method, label, "500").inc()
        REQUEST_LATENCY.labels(request.method, label).observe(elapsed)
        raise
    elapsed = time.perf_counter() - start
    route = request.scope.get("route")
    label = getattr(route, "path", path)
    REQUEST_COUNT.labels(request.method, label, str(response.status_code)).inc()
    REQUEST_LATENCY.labels(request.method, label).observe(elapsed)
    response.headers["X-Trace-Id"] = trace_id
    response.headers["X-Response-Time-Ms"] = f"{elapsed * 1000:.2f}"
    return response


@app.exception_handler(APIError)
async def api_error_handler(request: Request, exc: APIError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.http_status,
        content=envelope(None, exc.code, exc.message),
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = exc.errors()
    first = errors[0] if errors else {}
    raw_field = ".".join(str(part) for part in first.get("loc", [])[1:]) or "参数"
    field = {"username": "用户名", "password": "密码", "subject_id": "影片 ID", "value": "评分"}.get(raw_field, raw_field)
    raw = str(first.get("msg") or "参数校验失败")
    # pydantic 的 msg 带机器味（"Value error, xxx" / "String should have at least..."），
    # 转成人话，别让用户看到 pydantic 的内部措辞
    if raw.startswith("Value error, "):
        message = raw[len("Value error, "):]
    elif "at least" in raw and "characters" in raw:
        message = f"{field} 长度太短"
    elif "at most" in raw and "characters" in raw:
        message = f"{field} 长度超限"
    else:
        message = f"{field} 格式不正确"
    return JSONResponse(
        status_code=400,
        content=envelope(None, 40001, message),
    )


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled error trace_id=%s path=%s", get_trace_id(), request.url.path)
    return JSONResponse(
        status_code=500,
        content=envelope(None, 50001, "服务内部异常"),
    )


@app.on_event("startup")
def on_startup() -> None:
    logger.info(
        "MovieRec API started env=%s trace_id=%s",
        app_env(),
        get_trace_id(),
    )
