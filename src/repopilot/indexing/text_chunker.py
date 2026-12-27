"""非 Python 文本文件与语法错误的 Python 文件的切块策略：按行切块，不重叠。"""

from __future__ import annotations

from repopilot.indexing.python_parser import KIND_TEXT, ChunkData


def chunk_text(text: str, max_lines: int = 80) -> list[ChunkData]:
    """按固定行数切块。行本身不被截断，空文本返回空列表。"""
    if max_lines < 1:
        raise ValueError("max_lines 必须大于 0")
    lines = text.splitlines()
    return [
        ChunkData(
            kind=KIND_TEXT,
            start_line=start + 1,
            end_line=min(start + max_lines, len(lines)),
            content="\n".join(lines[start : start + max_lines]),
        )
        for start in range(0, len(lines), max_lines)
    ]
