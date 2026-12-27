"""单元测试：配置、异常、日志。"""

import logging
from pathlib import Path

import pytest

from repopilot.config import Settings, mask_secret
from repopilot.exceptions import (
    InvalidArgumentError,
    InvalidToolArgumentsError,
    NotFoundError,
    RepoPilotError,
    ToolError,
    ToolPermissionDeniedError,
    UnknownToolError,
)
from repopilot.logging_config import setup_logging


def make_settings(**overrides) -> Settings:
    # 测试中禁止读取开发者本机的 .env，否则结果取决于运行环境
    return Settings(_env_file=None, **overrides)


def test_defaults_are_offline_safe():
    s = make_settings()
    assert s.retrieval_mode == "keyword"
    assert s.effective_retrieval_mode == "keyword"
    assert not s.llm_configured and not s.embedding_configured
    assert s.repopilot_host == "127.0.0.1"


def test_hybrid_requires_full_embedding_config():
    s = make_settings(
        retrieval_mode="hybrid",
        embedding_api_key="k",
        embedding_base_url="https://example.com/v1",
    )
    assert s.effective_retrieval_mode == "keyword"  # 缺少模型名，不得冒充混合检索

    s.embedding_model = "emb-1"
    assert s.effective_retrieval_mode == "hybrid"


def test_blank_key_treated_as_unconfigured():
    s = make_settings(llm_api_key="   ", llm_base_url="https://x", llm_model="m")
    assert s.llm_api_key is None
    assert not s.llm_configured


def test_env_prefix_fields_are_loaded(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LLM_MODEL", "gpt-x")
    monkeypatch.setenv("MAX_FILES", "5")
    s = make_settings()
    assert s.llm_model == "gpt-x" and s.max_files == 5


def test_env_names_match_env_example(monkeypatch: pytest.MonkeyPatch):
    """.env.example 里写的变量名必须真的生效。"""
    monkeypatch.setenv("REPOPILOT_PORT", "8765")
    monkeypatch.setenv("REPOPILOT_HOST", "0.0.0.0")
    monkeypatch.setenv("REPOPILOT_DATA_DIR", "D:/rp-data")
    monkeypatch.setenv("RETRIEVAL_MODE", "hybrid")
    s = make_settings()
    assert (s.repopilot_port, s.repopilot_host) == (8765, "0.0.0.0")
    assert s.repopilot_data_dir == Path("D:/rp-data")
    assert s.retrieval_mode == "hybrid"


def test_generic_env_vars_do_not_leak_into_settings(monkeypatch: pytest.MonkeyPatch):
    # 系统里常见的 PORT、HOST 不应影响配置
    monkeypatch.setenv("PORT", "9999")
    monkeypatch.setenv("HOST", "example.com")
    s = make_settings()
    assert (s.repopilot_port, s.repopilot_host) == (8000, "127.0.0.1")


def test_invalid_retrieval_mode_rejected():
    with pytest.raises(ValueError):
        make_settings(retrieval_mode="vector")


def test_relative_data_dir_is_resolved_from_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert make_settings(repopilot_data_dir="data").resolved_data_dir == tmp_path / "data"


def test_mask_secret():
    assert mask_secret("sk-abcdef1234") == "****1234"
    assert mask_secret("ab") == "**"
    assert mask_secret(None) is None


def test_agent_defaults_are_bounded():
    s = make_settings()
    assert (s.agent_max_steps, s.agent_timeout_seconds) == (24, 180)
    assert s.agent_tool_result_max_bytes == 20_000
    assert s.agent_max_consecutive_failures == 3


def test_agent_settings_are_loaded_from_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AGENT_MAX_STEPS", "5")
    monkeypatch.setenv("AGENT_TIMEOUT_SECONDS", "12.5")
    monkeypatch.setenv("AGENT_TOOL_RESULT_MAX_BYTES", "4096")
    monkeypatch.setenv("AGENT_MAX_CONSECUTIVE_FAILURES", "1")
    s = make_settings()
    assert (s.agent_max_steps, s.agent_timeout_seconds) == (5, 12.5)
    assert (s.agent_tool_result_max_bytes, s.agent_max_consecutive_failures) == (4096, 1)


@pytest.mark.parametrize(
    "overrides",
    [
        {"agent_max_steps": 0},
        {"agent_timeout_seconds": 0},
        {"agent_tool_result_max_bytes": 10},
        {"agent_max_consecutive_failures": 0},
    ],
)
def test_invalid_agent_settings_are_rejected(overrides):
    with pytest.raises(ValueError):
        make_settings(**overrides)


def test_exception_hierarchy_and_codes():
    for exc, code, status in (
        (InvalidArgumentError("bad"), "invalid_argument", 400),
        (NotFoundError("gone"), "not_found", 404),
        (ToolError("boom"), "tool_error", 400),
        (UnknownToolError("nope"), "unknown_tool", 400),
        (InvalidToolArgumentsError("bad args"), "invalid_tool_arguments", 400),
        (ToolPermissionDeniedError("denied"), "tool_permission_denied", 400),
    ):
        assert isinstance(exc, RepoPilotError)
        assert (exc.code, exc.http_status, str(exc)) == (code, status, exc.message)
    assert issubclass(UnknownToolError, ToolError)
    assert issubclass(InvalidToolArgumentsError, ToolError)
    assert issubclass(ToolPermissionDeniedError, ToolError)
    assert RepoPilotError("x", details={"a": 1}).details == {"a": 1}
    assert RepoPilotError("x").details == {}


def test_setup_logging_silences_httpx_and_is_repeatable():
    setup_logging(level=logging.DEBUG)
    setup_logging(level=logging.INFO)
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("repopilot.x").isEnabledFor(logging.INFO)
    assert not logging.getLogger("repopilot.x").isEnabledFor(logging.DEBUG)
