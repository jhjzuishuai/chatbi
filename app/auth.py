# -*- coding: utf-8 -*-
"""可选 API Key 鉴权：默认关闭，不破坏本地演示与现有测试。

前端「设置」页会显示当前是否开启；开启后所有 /query、/chat/stream 等
写接口需在请求头带 X-API-Key。读接口（/health、/schema）保持公开，
方便探活与元数据浏览。
"""
from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import Header, HTTPException, status

from .config import settings


class APIKeyGuard:
    def __init__(self, enabled: bool, key: str | None) -> None:
        self.enabled = bool(enabled and key)
        self.key = key or ""

    def check(self, provided: str | None) -> None:
        if not self.enabled:
            return
        # compare_digest 避免时序侧信道；空值直接拒绝
        if not provided or not hmac.compare_digest(provided, self.key):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="缺少或无效的 X-API-Key",
                headers={"WWW-Authenticate": "ApiKey"},
            )

    def status(self) -> dict:
        return {"enabled": self.enabled, "header": "X-API-Key"}


guard = APIKeyGuard(settings.auth_enabled, settings.auth_key)


def require_api_key(x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None) -> None:
    """作为 FastAPI 依赖挂到需要保护的路由上。"""
    guard.check(x_api_key)
