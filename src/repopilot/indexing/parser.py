"""解析入口：按文件类型选择解析器，并把语法错误降级为文本切块。"""

from __future__ import annotations

from dataclasses import dataclass

from repopilot.indexing.python_parser import PythonAnalysis, analyze_python
from repopilot.indexing.text_chunker import chunk_text
from repopilot.logging_config import get_logger

_logger = get_logger(__name__)

# 与 File.parse_status 对应
PARSE_OK = "ok"
PARSE_FALLBACK = "fallback"  # Python 文件语法错误，已降级为文本切块
PARSE_TEXT = "text"  # 非 Python 文本文件

# ast.parse 对空字节、缩进异常等抛 ValueError；极深的嵌套会触发 RecursionError
_PARSE_ERRORS = (SyntaxError, ValueError, RecursionError, MemoryError)


@dataclass(frozen=True)
class ParsedFile:
    analysis: PythonAnalysis
    parse_status: str
    lang: str


def parse_file(
    rel_path: str, suffix: str, text: str, *, module_path: str, max_lines: int
) -> ParsedFile:
    """解析单个文件，永不抛出解析异常。"""
    if suffix in (".py", ".pyi"):
        try:
            return ParsedFile(analyze_python(text, module_path), PARSE_OK, "python")
        except _PARSE_ERRORS as exc:
            _logger.warning("语法解析失败，降级为文本切块: %s (%s)", rel_path, type(exc).__name__)
            return ParsedFile(
                PythonAnalysis(chunks=chunk_text(text, max_lines)), PARSE_FALLBACK, "python"
            )
    return ParsedFile(PythonAnalysis(chunks=chunk_text(text, max_lines)), PARSE_TEXT, "text")
