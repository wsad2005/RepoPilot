"""LLM 客户端与传输层：成功解析、错误分类、重试策略。全部用 respx 拦截请求，不访问真实服务。"""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from repopilot.config import Settings
from repopilot.exceptions import (
    LLMAuthError,
    LLMConnectionError,
    LLMContextLengthError,
    LLMError,
    LLMNotConfiguredError,
    LLMRateLimitError,
    LLMRequestError,
    LLMResponseError,
    LLMServerError,
    LLMTimeoutError,
)
from repopilot.llm import transport
from repopilot.llm.client import LLMClient

BASE = "https://llm.example.com/v1"
URL = BASE + "/chat/completions"
MESSAGES = [{"role": "user", "content": "登录在哪里"}]


# 创建 httpx.Client 需要加载一次系统 CA 证书（Windows 上约 1 秒），所有测试共用一个客户端。
# 请求全部被 respx 拦截，不会真正发出。
_shared_http: httpx.Client | None = None


@pytest.fixture(scope="module", autouse=True)
def shared_http_client():
    global _shared_http
    _shared_http = httpx.Client()
    yield _shared_http
    _shared_http.close()
    _shared_http = None


def make_client(**overrides) -> LLMClient:
    params = {
        "api_key": "sk-test-key",
        "base_url": BASE,
        "model": "test-model",
        "backoff_seconds": 0,
        "http_client": _shared_http,
    }
    params.update(overrides)
    return LLMClient(**params)


def ok_body(content="登录在 auth.py", **extra):
    return {
        "choices": [
            {"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
        ],
        "usage": {"prompt_tokens": 12, "completion_tokens": 5},
        **extra,
    }


# ---------- 成功路径 ----------


@respx.mock
def test_chat_sends_openai_format_request_and_parses_response():
    route = respx.post(URL).mock(return_value=httpx.Response(200, json=ok_body()))
    with make_client() as client:
        result = client.chat(MESSAGES, temperature=0.2, max_tokens=100)
    request = route.calls.last.request
    assert request.headers["authorization"] == "Bearer sk-test-key"
    assert request.url.path == "/v1/chat/completions"
    body = json.loads(request.content)
    assert body["model"] == "test-model"
    assert body["messages"] == MESSAGES
    assert body["temperature"] == 0.2 and body["max_tokens"] == 100
    assert "tools" not in body
    assert result.content == "登录在 auth.py"
    assert result.tool_calls == ()
    assert (result.finish_reason, result.prompt_tokens, result.completion_tokens) == (
        "stop",
        12,
        5,
    )


@respx.mock
def test_tools_are_forwarded_when_given():
    tools = [{"type": "function", "function": {"name": "search_code", "parameters": {}}}]
    route = respx.post(URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "search_code",
                                        "arguments": '{"query": "x"}',
                                    },
                                },
                                {
                                    "id": "call_2",
                                    "type": "function",
                                    "function": {"name": "read_file", "arguments": "不是合法JSON"},
                                },
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        )
    )
    with make_client() as client:
        result = client.chat(MESSAGES, tools=tools)
    assert result.content == "" and result.finish_reason == "tool_calls"
    assert json.loads(route.calls.last.request.content)["tools"] == tools
    assert [(c.id, c.name, c.arguments) for c in result.tool_calls] == [
        ("call_1", "search_code", '{"query": "x"}'),
        ("call_2", "read_file", "不是合法JSON"),
    ]


@respx.mock
def test_base_url_trailing_slash_is_normalised():
    respx.post(URL).mock(return_value=httpx.Response(200, json=ok_body()))
    with make_client(base_url=BASE + "/") as client:
        client.chat(MESSAGES)
    assert respx.post(URL).called


# ---------- 错误分类：不重试 ----------


@respx.mock
@pytest.mark.parametrize("status", [401, 403])
def test_auth_error_is_not_retried(status):
    route = respx.post(URL).mock(
        return_value=httpx.Response(status, json={"error": {"message": "Invalid API key"}})
    )
    with make_client() as client, pytest.raises(LLMAuthError) as info:
        client.chat(MESSAGES)
    assert route.call_count == 1
    error = info.value
    assert error.code == "llm_auth_error" and not error.retryable
    assert error.details["status_code"] == status
    assert error.details["provider_message"] == "Invalid API key"


@respx.mock
def test_context_length_error_is_reported_distinctly():
    respx.post(URL).mock(
        return_value=httpx.Response(
            400, json={"error": {"code": "context_length_exceeded", "message": "too long"}}
        )
    )
    with make_client() as client, pytest.raises(LLMContextLengthError):
        client.chat(MESSAGES)
    assert respx.post(URL).call_count == 1


@respx.mock
def test_context_length_detected_from_message_when_code_is_missing():
    respx.post(URL).mock(
        return_value=httpx.Response(
            413, json={"error": {"message": "This model's maximum context length is 4096 tokens"}}
        )
    )
    with make_client() as client, pytest.raises(LLMContextLengthError):
        client.chat(MESSAGES)


@respx.mock
def test_other_client_errors_are_request_errors():
    respx.post(URL).mock(
        return_value=httpx.Response(404, json={"error": {"message": "model not found"}})
    )
    with make_client() as client, pytest.raises(LLMRequestError) as info:
        client.chat(MESSAGES)
    assert info.value.details["status_code"] == 404 and not info.value.retryable


@respx.mock
def test_redirect_suggests_checking_base_url():
    respx.post(URL).mock(return_value=httpx.Response(301, headers={"Location": "https://x"}))
    with make_client() as client, pytest.raises(LLMRequestError) as info:
        client.chat(MESSAGES)
    assert "Base URL" in info.value.message


@respx.mock
@pytest.mark.parametrize(
    "body",
    [b"not json", {"choices": []}, {"choices": [{"message": {}}]}, {"foo": 1}],
)
def test_malformed_success_response_raises_response_error(body):
    if isinstance(body, bytes):
        response = httpx.Response(200, content=body)
    else:
        response = httpx.Response(200, json=body)
    respx.post(URL).mock(return_value=response)
    with make_client() as client, pytest.raises(LLMResponseError) as info:
        client.chat(MESSAGES)
    assert info.value.code == "llm_invalid_response"


def test_missing_api_key_is_rejected_before_any_request():
    with pytest.raises(LLMNotConfiguredError), make_client(api_key=""):
        pass


def test_from_settings_reports_which_fields_are_missing(tmp_path):
    settings = Settings(repopilot_data_dir=tmp_path, _env_file=None, llm_model="m")
    with pytest.raises(LLMNotConfiguredError) as info:
        LLMClient.from_settings(settings)
    assert info.value.details["missing"] == ["LLM_API_KEY", "LLM_BASE_URL"]


@respx.mock
def test_from_settings_passes_timeout_and_retry_limit(tmp_path):
    settings = Settings(
        repopilot_data_dir=tmp_path,
        _env_file=None,
        llm_api_key="k",
        llm_base_url=BASE,
        llm_model="m",
        llm_max_retries=0,
        llm_timeout_seconds=5,
    )
    respx.post(URL).mock(side_effect=httpx.ReadTimeout("slow"))
    with LLMClient.from_settings(settings, backoff_seconds=0, http_client=_shared_http) as client:
        assert client.model == "m"
        with pytest.raises(LLMTimeoutError) as info:
            client.chat(MESSAGES)
    # 重试次数为 0：只请求一次；超时值来自配置
    assert respx.post(URL).call_count == 1
    assert info.value.details == {"timeout_seconds": 5}


# ---------- 错误分类：重试 ----------


@respx.mock
def test_rate_limit_is_retried_and_honours_retry_after(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(transport.time, "sleep", sleeps.append)
    route = respx.post(URL).mock(
        side_effect=[
            httpx.Response(
                429, headers={"Retry-After": "1"}, json={"error": {"message": "slow down"}}
            ),
            httpx.Response(200, json=ok_body("第二次成功")),
        ]
    )
    with make_client() as client:
        result = client.chat(MESSAGES)
    assert route.call_count == 2 and result.content == "第二次成功"
    assert sleeps == [1.0]


@respx.mock
def test_retry_after_is_capped(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(transport.time, "sleep", sleeps.append)
    respx.post(URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "120"}),
            httpx.Response(200, json=ok_body()),
        ]
    )
    with make_client(backoff_seconds=0.1) as client:
        client.chat(MESSAGES)
    assert sleeps == [5.0]


@respx.mock
def test_backoff_is_exponential_when_no_retry_after(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(transport.time, "sleep", sleeps.append)
    respx.post(URL).mock(
        side_effect=[
            httpx.Response(503, json={"error": {"message": "down"}}),
            httpx.Response(500, json={"error": {"message": "down"}}),
            httpx.Response(200, json=ok_body()),
        ]
    )
    with make_client(backoff_seconds=0.5) as client:
        client.chat(MESSAGES)
    assert sleeps == [0.5, 1.0]


@respx.mock
def test_gives_up_after_max_retries():
    route = respx.post(URL).mock(
        side_effect=[
            httpx.Response(500, json={}),
            httpx.Response(502, json={}),
            httpx.Response(503, json={}),
        ]
    )
    with make_client(max_retries=2) as client, pytest.raises(LLMServerError) as info:
        client.chat(MESSAGES)
    assert route.call_count == 3
    assert info.value.details["attempt"] == 3 and info.value.retryable


@respx.mock
def test_retries_can_be_disabled():
    route = respx.post(URL).mock(return_value=httpx.Response(429, json={}))
    with make_client(max_retries=0) as client, pytest.raises(LLMRateLimitError):
        client.chat(MESSAGES)
    assert route.call_count == 1


@respx.mock
def test_timeout_is_retried_then_reported():
    route = respx.post(URL).mock(side_effect=httpx.ReadTimeout("read timed out"))
    with make_client(max_retries=1) as client, pytest.raises(LLMTimeoutError) as info:
        client.chat(MESSAGES)
    assert route.call_count == 2
    assert info.value.details == {"timeout_seconds": 60}


@respx.mock
def test_per_call_timeout_overrides_the_client_default():
    """有总时限的调用方（Agent）可以把单次请求限制在剩余时间内。"""
    respx.post(URL).mock(side_effect=httpx.ReadTimeout("read timed out"))
    with make_client(max_retries=0) as client, pytest.raises(LLMTimeoutError) as info:
        client.chat(MESSAGES, timeout=7.5)
    assert info.value.details == {"timeout_seconds": 7.5}


@respx.mock
def test_connection_error_does_not_leak_url():
    respx.post(URL).mock(side_effect=httpx.ConnectError(f"cannot connect to {URL}"))
    with make_client(max_retries=0) as client, pytest.raises(LLMConnectionError) as info:
        client.chat(MESSAGES)
    error = info.value
    assert error.details == {"error_type": "ConnectError"}
    assert "llm.example.com" not in error.message + str(error.details)


# ---------- 异常体系一致性 ----------


@pytest.mark.parametrize(
    "error_class",
    [
        LLMAuthError,
        LLMRateLimitError,
        LLMTimeoutError,
        LLMConnectionError,
        LLMServerError,
        LLMRequestError,
        LLMContextLengthError,
        LLMResponseError,
        LLMNotConfiguredError,
    ],
)
def test_every_llm_error_has_code_status_and_retry_flag(error_class):
    error = error_class("x")
    assert isinstance(error, LLMError)
    assert error.code and error.http_status >= 400
    assert isinstance(error.retryable, bool)
