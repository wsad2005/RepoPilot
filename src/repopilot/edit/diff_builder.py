"""统一 Diff（unified diff）生成。

换行处理：Windows 上的文件常用 CRLF。Diff 与修改匹配都在把 CRLF 规范为 LF 的文本上进行，
这样用户或模型给出的多行文本不必关心换行风格；写回文件时再恢复原来的风格（见 planner / applier）。
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass

CRLF = "\r\n"
LF = "\n"


def detect_newline(text: str) -> str:
    """文件主要使用的换行符：含 CRLF 即按 CRLF 处理，否则 LF。"""
    return CRLF if CRLF in text else LF


def normalize_newlines(text: str) -> str:
    """把 CRLF 换行规范为 LF，便于比较与匹配。"""
    return text.replace(CRLF, LF)


def restore_newlines(text: str, newline: str) -> str:
    """把 LF 文本转换成指定的换行风格。"""
    return text.replace(LF, newline) if newline != LF else text


def split_lines(text: str) -> list[str]:
    """只按 ``\\n`` 切行并保留行尾换行符。

    不用 ``str.splitlines``：它还会把换页符、垂直制表符等当作行边界，与文件的真实行划分不一致。
    """
    if not text:
        return []
    parts = text.split(LF)
    lines = [part + LF for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


@dataclass(frozen=True)
class DiffStats:
    added: int
    removed: int


NO_NEWLINE_MARK = "\\ No newline at end of file\n"


def build_unified_diff(old: str, new: str, rel_path: str, *, context: int = 3) -> str:
    """生成 ``a/<path>`` → ``b/<path>`` 形式的统一 Diff（输入应为已规范为 LF 的文本）。

    末尾没有换行的行会被 difflib 原样输出（不带 ``\\n``），相邻两行会连在一起；
    这里按 unified diff 的惯例补上换行并追加“文件末尾没有换行”的标记行。
    """
    diff = difflib.unified_diff(
        split_lines(old),
        split_lines(new),
        fromfile=f"a/{rel_path}",
        tofile=f"b/{rel_path}",
        n=context,
    )
    lines: list[str] = []
    for line in diff:
        if line.endswith("\n"):
            lines.append(line)
        else:
            lines.append(line + "\n" + NO_NEWLINE_MARK)
    return "".join(lines)


def diff_stats(diff_text: str) -> DiffStats:
    """统计 Diff 中增加与删除的行数（不把文件头 ``---`` / ``+++`` 与标记行计入）。"""
    added = removed = 0
    for line in split_lines(diff_text):
        if line.startswith(("+++", "---", "\\")):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return DiffStats(added=added, removed=removed)
