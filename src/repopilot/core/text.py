"""文本处理的小工具。"""

from __future__ import annotations


def truncate_utf8(text: str, max_bytes: int, marker: str) -> tuple[str, bool]:
    """把 ``text`` 截断到 UTF-8 编码后不超过 ``max_bytes`` 字节。

    先按字符累计字节数再截断：直接切字节会切在多字节字符中间，解码出的替换字符反而可能超出上限。
    返回 (截断后的文本, 是否发生了截断)；发生截断时在末尾追加 ``marker``（计入上限）。
    """
    if len(text.encode("utf-8")) <= max_bytes:
        return text, False
    budget = max(max_bytes - len(marker.encode("utf-8")), 0)
    kept: list[str] = []
    used = 0
    for char in text:
        size = len(char.encode("utf-8"))
        if used + size > budget:
            break
        kept.append(char)
        used += size
    return "".join(kept) + marker, True
