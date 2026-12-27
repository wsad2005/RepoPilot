"""OpenAI 兼容接口的 HTTP 传输层：超时、错误分类与重试。

对话与 Embedding 接口只在请求体上不同，HTTP 层面的处理完全一致，因此共用这一层。

重试策略（只重试“再试一次可能成功”的错误）：

- 429 限流、5xx 服务端错误、超时、连接失败 → 最多重试 ``max_retries`` 次
- 401 / 403 密钥错误、400 请求不合法、响应格式错误 → 不重试，直接抛出

重试之间按 ``backoff_seconds`` 指数退避；429 响应若带有 ``Retry-After`` 则以其为准（最长 5 秒）。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx

from repopilot.exceptions import (
    LLMAuthError,
    LLMConnectionError,
    LLMContextLengthError,
    LLMError,
    LLMRateLimitError,
    LLMRequestError,
    LLMResponseError,
    LLMServerError,
    LLMTimeoutError,
)
from repopilot.logging_config import get_logger

_logger = get_logger(__name__)

_MAX_RETRY_AFTER_SECONDS = 5.0
_MAX_PROVIDER_MESSAGE_CHARS = 300

# 重试前被调用：(错误, 第几次尝试, 等待秒数)。用于测试与将来的可观察性
OnRetry = Callable[[LLMError, int, float], None]


def _provider_message(body: Any) -> str | None:
    """提取服务端错误信息，用于排查。只保留文本并截断，避免回显过大的响应。"""
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return error["message"][:_MAX_PROVIDER_MESSAGE_CHARS]
    for candidate in (error, body.get("message")):
        if isinstance(candidate, str):
            return candidate[:_MAX_PROVIDER_MESSAGE_CHARS]
    return None


def _is_context_length_error(body: Any, message: str | None) -> bool:
    """各家服务对“上下文超长”的写法不同，同时按错误码和错误信息判断。"""
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    if isinstance(code, str) and code == "context_length_exceeded":
        return True
    return bool(message) and "context length" in message.lower()


def classify_response(response: httpx.Response) -> LLMError | None:
    """把响应转换成具体的异常；2xx 返回 None。"""
    status = response.status_code
    if 200 <= status < 300:
        return None
    try:
        body = response.json()
    except ValueError:
        body = None
    details = {"status_code": status, "provider_message": _provider_message(body)}
    if status in (401, 403):
        return LLMAuthError(f"大模型服务拒绝了密钥（HTTP {status}）", details=details)
    if status == 429:
        return LLMRateLimitError("大模型服务限流或配额不足（HTTP 429）", details=details)
    if status >= 500:
        return LLMServerError(f"大模型服务出错（HTTP {status}）", details=details)
    if 300 <= status < 400:
        # 不跟随重定向：OpenAI 兼容接口不应重定向，出现它通常说明 Base URL 写错了
        return LLMRequestError(
            f"大模型服务返回了重定向（HTTP {status}），请检查 Base URL 是否正确", details=details
        )
    if _is_context_length_error(body, details["provider_message"]):
        return LLMContextLengthError("输入内容超过模型的上下文长度上限", details=details)
    return LLMRequestError(f"大模型服务拒绝了请求（HTTP {status}）", details=details)


def _retry_after_seconds(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return min(float(value), _MAX_RETRY_AFTER_SECONDS)
    except ValueError:
        return None


def _wait_before_retry(
    error: LLMError,
    attempt: int,
    backoff_seconds: float,
    retry_after: float | None,
    on_retry: OnRetry | None,
) -> None:
    delay = retry_after if retry_after is not None else backoff_seconds * (2 ** (attempt - 1))
    _logger.warning(
        "调用模型服务失败（%s），第 %d 次尝试，%.1f 秒后重试", error.code, attempt, delay
    )
    if on_retry is not None:
        on_retry(error, attempt, delay)
    if delay > 0:
        time.sleep(delay)


def post_json(
    client: httpx.Client,
    url: str,
    *,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
    max_retries: int = 2,
    backoff_seconds: float = 0.5,
    on_retry: OnRetry | None = None,
) -> Any:
    """发送一个 JSON POST 请求并返回解析后的响应体。失败时抛出分类后的 LLMError。"""
    if max_retries < 0:
        raise ValueError("max_retries must be >= 0")
    attempts = max_retries + 1
    for attempt in range(1, attempts + 1):
        last = attempt == attempts

        try:
            response = client.post(url, json=payload, headers=headers, timeout=timeout)
        except httpx.TimeoutException as exc:
            error: LLMError = LLMTimeoutError(
                f"请求模型服务超时（{timeout:g} 秒）", details={"timeout_seconds": timeout}
            )
            retry_after = None
            cause = exc
        except httpx.TransportError as exc:
            # 连接失败、连接被重置等。异常文本可能带有 URL，不原样放进响应
            error = LLMConnectionError(
                "无法连接到模型服务", details={"error_type": type(exc).__name__}
            )
            retry_after = None
            cause = exc
        else:
            error = classify_response(response)
            if error is None:
                try:
                    return response.json()
                except ValueError as exc:
                    raise LLMResponseError("模型服务返回的不是合法 JSON") from exc
            error.details["attempt"] = attempt
            retry_after = _retry_after_seconds(response)
            cause = None

        if last or not error.retryable:
            raise error from cause
        _wait_before_retry(error, attempt, backoff_seconds, retry_after, on_retry)

    raise AssertionError("重试循环未按预期结束")  # pragma: no cover
