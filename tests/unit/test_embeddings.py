"""Embedding Provider：批量拆分、结果归位、向量校验。用 respx 拦截请求。"""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from repopilot.config import Settings
from repopilot.exceptions import LLMNotConfiguredError, LLMResponseError
from repopilot.retrieval.embeddings import (
    EMBEDDING_INPUT_MAX_CHARS,
    OpenAICompatibleEmbedding,
    embedding_input,
)

BASE = "https://embed.example.com/v1"
URL = BASE + "/embeddings"


# 创建 httpx.Client 需要加载一次系统 CA 证书，所有测试共用一个客户端；请求全部被 respx 拦截
_shared_http: httpx.Client | None = None


@pytest.fixture(scope="module", autouse=True)
def shared_http_client():
    global _shared_http
    _shared_http = httpx.Client()
    yield _shared_http
    _shared_http.close()
    _shared_http = None


def make_provider(**overrides) -> OpenAICompatibleEmbedding:
    params = {
        "api_key": "sk-embed",
        "base_url": BASE,
        "model": "embed-model",
        "backoff_seconds": 0,
        "http_client": _shared_http,
    }
    params.update(overrides)
    return OpenAICompatibleEmbedding(**params)


def embeddings_response(vectors):
    # 故意把顺序打乱并带上 index，验证客户端会按 index 归位
    data = [
        {"index": index, "embedding": vector}
        for index, vector in reversed(list(enumerate(vectors)))
    ]
    return httpx.Response(200, json={"data": data, "model": "embed-model"})


@respx.mock
def test_batches_are_split_and_results_restored_to_input_order():
    route = respx.post(URL).mock(
        side_effect=[
            embeddings_response([[1.0, 0.0], [0.0, 1.0]]),
            embeddings_response([[1.0, 1.0], [2.0, 2.0]]),
            embeddings_response([[3.0, 3.0]]),
        ]
    )
    with make_provider(batch_size=2) as provider:
        vectors = provider.embed(["a", "b", "c", "d", "e"])
    assert vectors == [[1.0, 0.0], [0.0, 1.0], [1.0, 1.0], [2.0, 2.0], [3.0, 3.0]]
    assert route.call_count == 3
    first = route.calls[0].request
    assert first.headers["authorization"] == "Bearer sk-embed"
    payload = json.loads(first.content)
    assert payload == {"model": "embed-model", "input": ["a", "b"]}


@respx.mock
def test_empty_input_sends_no_request():
    route = respx.post(URL)
    with make_provider() as provider:
        assert provider.embed([]) == []
    assert not route.called


@respx.mock
def test_dimensions_are_learned_and_enforced_across_batches():
    route = respx.post(URL).mock(
        side_effect=[
            embeddings_response([[1.0, 0.0], [0.0, 1.0]]),
            embeddings_response([[1.0, 1.0, 1.0]]),  # 第二批维度不同
        ]
    )
    with make_provider(batch_size=2) as provider, pytest.raises(LLMResponseError) as info:
        provider.embed(["a", "b", "c"])
    assert info.value.details == {"expected": 2, "actual": 3}
    assert route.call_count == 2


@pytest.mark.parametrize(
    "vectors",
    [
        [[1.0]],
        [[1.0], [1.0, 2.0], [1.0]],  # 同一批内维度不一致
        [[1.0], ["x"], [1.0]],  # 非数值
        [[1.0], [], [1.0]],  # 空向量
    ],
)
@respx.mock
def test_invalid_vectors_are_rejected(vectors):
    respx.post(URL).mock(return_value=embeddings_response(vectors))
    with make_provider() as provider, pytest.raises(LLMResponseError):
        provider.embed(["a", "b", "c"])


@respx.mock
def test_count_mismatch_is_rejected():
    respx.post(URL).mock(return_value=embeddings_response([[1.0]]))
    with make_provider() as provider, pytest.raises(LLMResponseError) as info:
        provider.embed(["a", "b", "c"])
    assert info.value.details == {"expected": 3, "received": 1}


@respx.mock
def test_missing_data_is_rejected():
    respx.post(URL).mock(return_value=httpx.Response(200, json={"model": "x"}))
    with make_provider() as provider, pytest.raises(LLMResponseError):
        provider.embed(["a"])


@respx.mock
def test_missing_index_keeps_arrival_order():
    respx.post(URL).mock(
        return_value=httpx.Response(
            200, json={"data": [{"embedding": [1.0]}, {"embedding": [2.0]}]}
        )
    )
    with make_provider() as provider:
        assert provider.embed(["a", "b"]) == [[1.0], [2.0]]


def test_from_settings_reports_missing_fields(tmp_path):
    settings = Settings(repopilot_data_dir=tmp_path, _env_file=None, embedding_model="m")
    with pytest.raises(LLMNotConfiguredError) as info:
        OpenAICompatibleEmbedding.from_settings(settings)
    assert info.value.details["missing"] == ["EMBEDDING_API_KEY", "EMBEDDING_BASE_URL"]


def test_embedding_input_includes_metadata_and_truncates():
    text = embedding_input(
        "shop/auth.py",
        "function",
        "login",
        "校验用户名与密码",
        "def login():\n    ...",
    )
    assert text.startswith("File: shop/auth.py\nfunction login\n校验用户名与密码\ndef login():")
    long = embedding_input("a.py", "text", None, None, "x" * (EMBEDDING_INPUT_MAX_CHARS + 100))
    assert len(long) == EMBEDDING_INPUT_MAX_CHARS
