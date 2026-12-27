"""配置管理。

配置来源优先级：初始化参数 > 环境变量 > ``.env`` 文件 > 默认值（由 pydantic-settings 实现）。
字段名与 ``.env.example`` 中的变量名一一对应（不区分大小写），例如 ``LLM_API_KEY``。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_logger = logging.getLogger("repopilot.config")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---- 运行位置 ----
    # 环境变量按字段名读取（不区分大小写）。这三个字段带 repopilot_ 前缀，而不是 port / host：
    # PORT、HOST 这类通用变量名在系统里很常见，按它们读取会让配置被无关环境意外覆盖。
    repopilot_data_dir: Path = Path("data")
    repopilot_host: str = "127.0.0.1"
    repopilot_port: int = Field(default=8000, ge=1, le=65535)

    # ---- 检索 ----
    retrieval_mode: Literal["keyword", "hybrid"] = "keyword"
    # 一次检索返回的代码块数量
    search_top_k: int = Field(default=8, ge=1, le=50)
    # 送给大模型的代码证据的字符预算。按字符而不是 token 计数：无需分词器，也不依赖具体模型
    context_max_chars: int = Field(default=24_000, ge=1_000)
    # 多轮对话中保留的历史消息的字符预算
    history_max_chars: int = Field(default=6_000, ge=0)

    # ---- 大模型（OpenAI 兼容接口） ----
    llm_api_key: str | None = None
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_timeout_seconds: float = Field(default=60, gt=0)
    # 遇到限流、服务端错误、网络超时时的最多重试次数（0 表示不重试）
    llm_max_retries: int = Field(default=2, ge=0, le=5)

    # ---- Embedding（OpenAI 兼容接口） ----
    embedding_api_key: str | None = None
    embedding_base_url: str | None = None
    embedding_model: str | None = None
    embedding_timeout_seconds: float = Field(default=30, gt=0)
    # 每次请求最多携带的文本条数
    embedding_batch_size: int = Field(default=64, ge=1, le=2048)
    # 向量检索接受的最大余弦距离（0 为完全相同，1 为毫不相关）。向量检索总会返回“最近”的结果，
    # 哪怕它们其实并不相关；超过这个距离的结果视为不相关而丢弃。该值取决于 Embedding 模型，
    # 默认值是常见模型的保守估计，建议用实际模型测试后调整
    embedding_max_distance: float = Field(default=0.75, ge=0.0, le=2.0)

    # ---- 索引限制 ----
    max_file_bytes: int = Field(default=1_048_576, gt=0)
    max_files: int = Field(default=20_000, gt=0)
    text_chunk_lines: int = Field(default=80, ge=1)

    # ---- Agent ----
    # 一次任务最多记录的步骤数：每次模型调用与每次工具调用各算一步。防止模型在工具间来回打转
    agent_max_steps: int = Field(default=24, ge=1, le=200)
    # 单个任务的总时限（秒）。超过后任务以 TIMEOUT 结束；进行中的模型调用按剩余时间缩短超时
    agent_timeout_seconds: float = Field(default=180, gt=0)
    # 单个工具结果的上限（字节）。超过时截断并在轨迹中标记，避免一次结果撑爆模型上下文
    agent_tool_result_max_bytes: int = Field(default=20_000, ge=1_000)
    # 连续工具调用失败达到该次数即终止任务，避免模型反复发起同一个无效调用
    agent_max_consecutive_failures: int = Field(default=3, ge=1)

    @field_validator("llm_api_key", "embedding_api_key", mode="before")
    @classmethod
    def _blank_key_is_none(cls, value: object) -> object:
        """空字符串视为未配置，避免 ``LLM_API_KEY=`` 被当成一个有效密钥。"""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def resolved_data_dir(self) -> Path:
        """相对路径按当前工作目录解析为绝对路径。"""
        base = self.repopilot_data_dir
        return base if base.is_absolute() else Path.cwd() / base

    @property
    def embedding_configured(self) -> bool:
        return bool(self.embedding_api_key and self.embedding_base_url and self.embedding_model)

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key and self.llm_base_url and self.llm_model)

    @property
    def effective_retrieval_mode(self) -> Literal["keyword", "hybrid"]:
        """实际生效的检索模式。

        只有“配置为 hybrid”且“Embedding 三项齐全”时才是 hybrid，否则一律 keyword。
        这里不做静默降级：用户要求 hybrid 却缺配置时，记录一条 WARNING 说明原因，
        检索接口与界面展示的都是这个函数的返回值。
        """
        if self.retrieval_mode == "hybrid":
            if self.embedding_configured:
                return "hybrid"
            _logger.warning("RETRIEVAL_MODE=hybrid 但 Embedding 配置不完整，实际使用 keyword 检索")
        return "keyword"


def mask_secret(value: str | None) -> str | None:
    """脱敏显示密钥：只保留末 4 位。空值原样返回。"""
    if not value:
        return value
    if len(value) <= 4:
        return "*" * len(value)
    return f"****{value[-4:]}"
