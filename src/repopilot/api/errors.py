"""统一错误响应。

所有业务异常被转换为：``{"error": {"code": "...", "message": "...", "details": {...}}}``。
前端据此展示提示；``code`` 是稳定的字符串，不应依赖 message 文本做判断。
"""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from repopilot.exceptions import RepoPilotError, StorageError
from repopilot.logging_config import get_logger

_logger = get_logger(__name__)


def error_response(
    status: int, code: str, message: str, details: dict[str, Any] | None = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, "details": details or {}}},
    )


def register_exception_handlers(app) -> None:
    @app.exception_handler(RepoPilotError)
    async def _business_error(request: Request, exc: RepoPilotError) -> JSONResponse:
        return error_response(exc.http_status, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def _invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        # 输入内容可能包含用户填写的任意值，只返回字段名与错误类型，避免回显敏感输入
        details = [
            {"field": ".".join(str(p) for p in e["loc"]), "type": e["type"]} for e in exc.errors()
        ]
        return error_response(400, "invalid_argument", "请求参数不合法", {"errors": details})

    @app.exception_handler(SQLAlchemyError)
    async def _storage_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        _logger.exception("数据库操作失败")
        return error_response(StorageError.http_status, StorageError.code, "数据库操作失败")
