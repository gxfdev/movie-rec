"""Prometheus 指标。"""

from prometheus_client import Counter, Histogram

REQUEST_COUNT = Counter(
    "movierec_http_requests_total",
    "HTTP requests processed by MovieRec API",
    ["method", "path", "status"],
)

REQUEST_LATENCY = Histogram(
    "movierec_http_request_duration_seconds",
    "HTTP request latency",
    ["method", "path"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0),
)

CACHE_HITS = Counter(
    "movierec_cache_hits_total",
    "Recommendation cache hits",
    ["kind"],
)

FALLBACKS = Counter(
    "movierec_recommend_fallbacks_total",
    "Recommendation fallback path",
    ["source"],
)

FEEDBACK = Counter(
    "movierec_feedback_total",
    "User feedback actions",
    ["action"],
)
