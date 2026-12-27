"""Embedding Provider：把文本转换成向量。

定义成协议（Protocol）而不是基类：向量库、检索服务只依赖 ``embed()`` 这一个方法，
测试时可以换成不需要网络的假实现，将来换别的向量服务也不用改调用方。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol

import httpx

from repopilot.config import Settings
from repopilot.exceptions import LLMNotConfiguredError, LLMResponseError
from repopilot.llm.transport import OnRetry, post_json

# 单条文本送入 Embedding 接口前的最大长度。多数模型的输入上限在几千个 token，
# 超长的代码块只保留开头部分，对“这段代码是关于什么”的语义影响很小
EMBEDDING_INPUT_MAX_CHARS = 4000


class EmbeddingProvider(Protocol):
    model_name: str

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


def embedding_input(
    rel_path: str, kind: str, name: str | None, docstring: str | None, content: str
) -> str:
    """构造一条代码块的 Embedding 输入文本。

    除了代码本身，还带上文件路径、符号名和文档字符串：这些是最能说明“这段代码做什么”的信息，
    而且比代码正文更接近自然语言，有助于把自然语言问题匹配到对应的代码。
    """
    parts = [f"File: {rel_path}", f"{kind} {name}" if name else kind]
    if docstring:
        parts.append(docstring)
    parts.append(content)
    return "\n".join(parts)[:EMBEDDING_INPUT_MAX_CHARS]


class OpenAICompatibleEmbedding:
    """通过 OpenAI 兼容的 ``/embeddings`` 接口生成向量。"""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        timeout_seconds: float = 30,
        batch_size: int = 64,
        max_retries: int = 2,
        backoff_seconds: float = 0.5,
        on_retry: OnRetry | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        if not api_key:
            raise LLMNotConfiguredError("未配置 Embedding API Key")
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        self.model_name = model
        # 向量维度由第一次成功响应确定，之后的响应必须与之一致
        self.dimensions: int | None = None
        self._batch_size = batch_size
        self._url = base_url.rstrip("/") + "/embeddings"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._backoff_seconds = backoff_seconds
        self._on_retry = on_retry
        self._client = http_client if http_client is not None else httpx.Client()
        self._owns_client = http_client is None

    @classmethod
    def from_settings(cls, settings: Settings, **overrides: Any) -> OpenAICompatibleEmbedding:
        if not settings.embedding_configured:
            missing = [
                name
                for name, value in (
                    ("EMBEDDING_API_KEY", settings.embedding_api_key),
                    ("EMBEDDING_BASE_URL", settings.embedding_base_url),
                    ("EMBEDDING_MODEL", settings.embedding_model),
                )
                if not value
            ]
            raise LLMNotConfiguredError(
                "未配置 Embedding 服务：请在 .env 中填写 " + "、".join(missing),
                details={"missing": missing},
            )
        return cls(
            api_key=settings.embedding_api_key or "",
            base_url=settings.embedding_base_url or "",
            model=settings.embedding_model or "",
            timeout_seconds=settings.embedding_timeout_seconds,
            batch_size=settings.embedding_batch_size,
            max_retries=settings.llm_max_retries,
            **overrides,
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> OpenAICompatibleEmbedding:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """批量生成向量，返回顺序与输入一致。空输入直接返回空列表，不发请求。"""
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch_vectors = self._embed_batch(texts[start : start + self._batch_size])
            if self.dimensions is None:
                self.dimensions = len(batch_vectors[0])
            vectors.extend(batch_vectors)
        return vectors

    def _embed_batch(self, batch: Sequence[str]) -> list[list[float]]:
        body = post_json(
            self._client,
            self._url,
            payload={"model": self.model_name, "input": list(batch)},
            headers=self._headers,
            timeout=self._timeout_seconds,
            max_retries=self._max_retries,
            backoff_seconds=self._backoff_seconds,
            on_retry=self._on_retry,
        )
        return _parse_embeddings(body, len(batch), self.dimensions)


def _parse_embeddings(body: Any, expected: int, known_dimensions: int | None) -> list[list[float]]:
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list) or len(data) != expected:
        raise LLMResponseError(
            "Embedding 响应中的向量数量与输入不一致",
            details={
                "expected": expected,
                "received": len(data) if isinstance(data, list) else None,
            },
        )
    # 接口不保证按输入顺序返回，按 index 归位；个别服务不返回 index，此时保持出现顺序
    indexed = [
        (item["index"] if isinstance(item.get("index"), int) else position, item)
        for position, item in enumerate(data)
        if isinstance(item, dict)
    ]
    vectors: list[list[float]] = []
    for position, (_, item) in enumerate(sorted(indexed, key=lambda pair: pair[0])):
        vector = item.get("embedding")
        if not isinstance(vector, list) or not vector:
            raise LLMResponseError(f"第 {position} 条 Embedding 结果不是向量")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vector):
            raise LLMResponseError(f"第 {position} 条 Embedding 向量包含非数值元素")
        vectors.append([float(v) for v in vector])
    if len(vectors) != expected:
        raise LLMResponseError("Embedding 响应中存在无法识别的条目")

    dimensions = len(vectors[0])
    # 混入维度不同的向量会让向量库的索引失效，因此必须严格一致
    if known_dimensions is not None and dimensions != known_dimensions:
        raise LLMResponseError(
            "Embedding 返回的向量维度与之前不一致",
            details={"expected": known_dimensions, "actual": dimensions},
        )
    if any(len(v) != dimensions for v in vectors):
        raise LLMResponseError("同一批 Embedding 结果的向量维度不一致")
    return vectors
