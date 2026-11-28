from __future__ import annotations

from typing import Any

from common.logging import get_trace_id


class APIError(Exception):
    def __init__(self, code: int, message: str, http_status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


def envelope(data: Any = None, code: int = 0, message: str = "ok") -> dict[str, Any]:
    return {
        "code": code,
        "message": message,
        "data": data,
        "trace_id": get_trace_id(),
    }
