"""测试辅助：不依赖网络的替身实现。

这些替身只用于验证调用链路的机制（批量、同步、融合、降级），不代表真实模型的效果。
"""

from __future__ import annotations

import copy
import json
import re
import zlib
from collections.abc import Sequence

from repopilot.exceptions import LLMRateLimitError
from repopilot.llm.client import ChatResult, ToolCall


class HashEmbedding:
    """确定性的离线 Embedding：把文本中的每个词哈希到一个固定维度的位置并累加。

    结果只取决于文本里的词，因此同一个词总会落到同一个位置。它的行为类似于“按词频匹配”，
    用来验证向量链路的机制，不能用来评价语义检索的质量。
    """

    model_name = "hash-embedding-test"
    dimensions = 64
    _word = re.compile(r"[a-z0-9_]+")

    def __init__(self) -> None:
        # 置为 True 后，embed() 模拟服务端限流，用于测试失败降级
        self.failing = False
        self.requests = 0

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.requests += 1
        if self.failing:
            raise LLMRateLimitError("模拟限流", details={"status_code": 429})
        vectors = []
        for text in texts:
            vector = [0.0] * self.dimensions
            for word in self._word.findall(text.lower()):
                vector[zlib.crc32(word.encode()) % self.dimensions] += 1.0
            norm = sum(v * v for v in vector) ** 0.5 or 1.0
            vectors.append([v / norm for v in vector])
        return vectors


class ScriptedLLM:
    """按顺序返回预设回答的假模型，并记录每次调用收到的完整消息列表与关键字参数。"""

    def __init__(self, replies: Sequence[ChatResult]) -> None:
        self.replies = list(replies)
        self.calls: list[list[dict]] = []
        self.kwargs: list[dict] = []

    def chat(self, messages, **kwargs) -> ChatResult:
        self.calls.append(copy.deepcopy(list(messages)))
        self.kwargs.append(dict(kwargs))
        if not self.replies:
            raise AssertionError("ScriptedLLM 的预设回答已用完")
        return self.replies.pop(0)


_call_counter = iter(range(1, 10_000))


def reply(content: str, *, prompt_tokens: int = 100, completion_tokens: int = 20) -> ChatResult:
    return ChatResult(
        content=content,
        tool_calls=(),
        finish_reason="stop",
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )


def tool_call(name: str, arguments, *, id: str = "") -> ToolCall:
    """构造一次工具调用。``arguments`` 可传字典（自动序列化）或原始字符串（测试非法 JSON）。"""
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)
    return ToolCall(id=id or f"call_{next(_call_counter)}", name=name, arguments=raw)


def tool_reply(*calls: ToolCall, content: str | None = None) -> ChatResult:
    return ChatResult(
        content=content or "",
        tool_calls=calls,
        finish_reason="tool_calls",
        prompt_tokens=100,
        completion_tokens=20,
    )


def make_test_client(tmp_path, llm=None, **settings_overrides):
    """带假模型的应用实例：配置了模型地址（假模型不会发请求），数据目录在临时目录下。"""
    from fastapi.testclient import TestClient

    from repopilot.config import Settings
    from repopilot.main import create_app

    settings = Settings(
        repopilot_data_dir=tmp_path / "data",
        _env_file=None,
        llm_api_key="sk-test",
        llm_base_url="https://llm.example.com/v1",
        llm_model="test-model",
        **settings_overrides,
    )
    return TestClient(create_app(settings, llm_client=llm))


def wait_for_run(client, run_id: int, statuses: set[str], timeout: float = 10.0) -> dict:
    """轮询任务直到进入给定状态之一；超时则失败并打印最后一次状态。"""
    import time

    deadline = time.monotonic() + timeout
    body = {}
    while time.monotonic() < deadline:
        body = client.get(f"/api/agent/runs/{run_id}").json()
        if body["status"] in statuses:
            return body
        time.sleep(0.02)
    raise AssertionError(f"任务未在 {timeout} 秒内进入 {statuses}，最后状态: {body}")
