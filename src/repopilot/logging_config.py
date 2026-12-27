"""日志初始化。

统一入口是 setup_logging()，由应用启动时调用一次。第三方库的冗余日志被静默到 WARNING，
其中 httpx 的日志尤其重要：它默认会打印请求行，调试级别下可能带出敏感请求头。
"""

from __future__ import annotations

import logging

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
DATE_FORMAT = "%H:%M:%S"

_NOISY_LOGGERS = ("httpx", "httpcore", "chromadb", "urllib3", "httpcore2", "httpx2")


def setup_logging(level: int = logging.INFO) -> None:
    """配置根日志记录器。``force=True`` 保证重复调用（例如测试中）也能得到一致结果。"""
    logging.basicConfig(level=level, format=LOG_FORMAT, datefmt=DATE_FORMAT, force=True)
    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    """模块内获取日志记录器的统一写法，自动带上 repopilot 前缀。"""
    return logging.getLogger(f"repopilot.{name}" if not name.startswith("repopilot") else name)
