"""口令、JWT 与用户标识。"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt

from common.config import env

USER_ID_RE = re.compile(r"^[0-9a-f]{16,32}$")
JWT_ALG = "HS256"


def _jwt_secret() -> str:
    return env("JWT_SECRET", "movie-rec-dev-secret-change-me") or "movie-rec-dev-secret-change-me"


def _user_salt() -> str:
    return env("USER_HASH_SALT", "movie-rec-dev-user-salt") or "movie-rec-dev-user-salt"


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000
    )
    return digest.hex(), salt


def verify_password(password: str, password_hash: str, salt: str) -> bool:
    candidate, _ = hash_password(password, salt)
    return hmac.compare_digest(candidate, password_hash)


def make_user_id(seed: str) -> str:
    digest = hashlib.sha256(f"{_user_salt()}:{seed}".encode("utf-8")).hexdigest()
    return digest[:24]


def random_user_id() -> str:
    return secrets.token_hex(12)


def is_valid_user_id(value: str | None) -> bool:
    return bool(value and USER_ID_RE.match(value))


def create_token(user_id: str, username: str, expires_hours: int = 168) -> str:
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": user_id,
        "username": username,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=expires_hours)).timestamp()),
        "iss": "movierec",
    }
    return jwt.encode(payload, _jwt_secret(), algorithm=JWT_ALG)


def decode_token(token: str) -> dict[str, Any]:
    return jwt.decode(
        token,
        _jwt_secret(),
        algorithms=[JWT_ALG],
        options={"require": ["exp", "sub"]},
    )


def hash_user_identifier(raw: str, salt: str | None = None) -> str:
    """站点用户标识脱敏：SHA-256(盐 + 原始ID) 前 24 位。"""
    salt = salt or _user_salt()
    return hashlib.sha256(f"{salt}:{raw}".encode("utf-8")).hexdigest()[:24]
