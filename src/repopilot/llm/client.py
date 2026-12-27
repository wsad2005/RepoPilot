"""OpenAI 兼容的对话接口客户端。

只负责三件事：按接口格式发请求、把响应解析成结构化结果、把失败转换成分类后的异常。
消息列表沿用 OpenAI 的字典格式，由上层（问答服务、Agent）构造，客户端不对语义做假设。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from repopilot.config import Settings
from repopilot.exceptions import LLMNotConfiguredError, LLMResponseError
from repopilot.llm.transport import OnRetry, post_json

# 一条消息，OpenAI 格式，例如 ``{"role": "user", "content": "..."}``
Message = dict[str, Any]
# 一个工具定义，OpenAI function calling 格式
ToolSpec = dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    """模型发起的一次工具调用。"""

    id: str
    name: str
    # 原始 JSON 字符串，未解析。参数的解析与校验由调用方负责，模型输出的参数可能是非法 JSON
    arguments: str


@dataclass(frozen=True)
class ChatResult:
    content: str
    tool_calls: tuple[ToolCall, ...]
    finish_reason: str | None
    prompt_tokens: int | None
    completion_tokens: int | None


class LLMClient:
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        timeout_seconds: float = 60,
        max_retries: int = 2,
        backoff_seconds: float = 0.5,
        on_retry: OnRetry | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        if not api_key:
            raise LLMNotConfiguredError("未配置大模型 API Key")
        self.model = model
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._backoff_seconds = backoff_seconds
        self._on_retry = on_retry
        # Base URL 指到版本路径，例如 https://api.openai.com/v1
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._client = http_client if http_client is not None else httpx.Client()
        self._owns_client = http_client is None

    @classmethod
    def from_settings(cls, settings: Settings, **overrides: Any) -> LLMClient:
        if not settings.llm_configured:
            missing = [
                name
                for name, value in (
                    ("LLM_API_KEY", settings.llm_api_key),
                    ("LLM_BASE_URL", settings.llm_base_url),
                    ("LLM_MODEL", settings.llm_model),
                )
                if not value
            ]
            raise LLMNotConfiguredError(
                "未配置大模型服务：请在 .env 中填写 " + "、".join(missing),
                details={"missing": missing},
            )
        return cls(
            api_key=settings.llm_api_key or "",
            base_url=settings.llm_base_url or "",
            model=settings.llm_model or "",
            timeout_seconds=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
            **overrides,
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> LLMClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def chat(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[ToolSpec] | None = None,
        temperature: float = 0.1,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        """调用对话接口。``tools`` 非空时允许模型发起工具调用。

        ``timeout`` 覆盖本次请求的超时（不传则用客户端默认值），供有总时限的调用方
        （例如 Agent 任务）把单次请求限制在剩余时间内。
        """
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            # 代码问答需要稳定、可复现的回答，默认用较低的随机性
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if tools:
            payload["tools"] = list(tools)
            payload["tool_choice"] = "auto"
        body = post_json(
            self._client,
            self._url,
            payload=payload,
            headers=self._headers,
            timeout=timeout if timeout is not None else self._timeout_seconds,
            max_retries=self._max_retries,
            backoff_seconds=self._backoff_seconds,
            on_retry=self._on_retry,
        )
        return _parse_chat(body)


def _parse_chat(body: Any) -> ChatResult:
    try:
        choice = body["choices"][0]
        message = choice["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMResponseError("模型响应缺少 choices[0].message") from exc

    content = message.get("content")
    if content is not None and not isinstance(content, str):
        raise LLMResponseError("模型响应的 content 不是文本")

    tool_calls: list[ToolCall] = []
    for raw in message.get("tool_calls") or []:
        try:
            function = raw["function"]
            tool_calls.append(
                ToolCall(
                    id=str(raw.get("id") or ""),
                    name=str(function["name"]),
                    arguments=str(function.get("arguments") or ""),
                )
            )
        except (KeyError, TypeError) as exc:
            raise LLMResponseError("模型响应中的 tool_calls 格式不正确") from exc

    usage = body.get("usage") or {}
    if not content and not tool_calls:
        # 既没有文本也没有工具调用：这不是一个可用的回答，不能当作空字符串交给上层
        raise LLMResponseError("模型返回了空消息")
    return ChatResult(
        content=content or "",
        tool_calls=tuple(tool_calls),
        finish_reason=choice.get("finish_reason"),
        prompt_tokens=_int_or_none(usage.get("prompt_tokens")),
        completion_tokens=_int_or_none(usage.get("completion_tokens")),
    )


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None
