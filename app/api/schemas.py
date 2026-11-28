from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

# 允许中英文、数字、下划线、短横线、点号（gxf.123 这类常见用户名不该被 400 拒掉）
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\u4e00-\u9fa5-]{3,32}$")


class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=6, max_length=64)

    @field_validator("username")
    @classmethod
    def valid_username(cls, value: str) -> str:
        value = value.strip()
        if not USERNAME_RE.match(value):
            raise ValueError("用户名只能包含中英文、数字、下划线和短横线，长度 3-32")
        return value


class LoginIn(BaseModel):
    username: str
    password: str


class FeedbackIn(BaseModel):
    user_id: str
    subject_id: str = Field(min_length=1, max_length=32)
    action: Literal["click", "favorite", "rate"]
    value: int = Field(default=1, ge=0, le=10)

    @field_validator("value")
    @classmethod
    def rating_range(cls, value: int) -> int:
        return value
