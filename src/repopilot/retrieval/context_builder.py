"""上下文组装：把检索结果变成送给大模型的代码证据。

每个代码块带一个标签（C1、C2……）。提示词要求模型引用标签而不是自己写文件路径，
这样回答里的引用一定能对应到真实提供的代码块，不会出现编造的路径。
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass

from repopilot.retrieval.types import SearchHit

# 单个代码块进入上下文的最大字符数。极少数函数或降级后的文本块很长，只保留开头
MAX_BLOCK_CHARS = 6000
_TRUNCATED_MARK = "\n… [代码过长，已截断]"
_MERGED_MARK = "\n… [相邻片段已合并]"


@dataclass(frozen=True)
class ContextBlock:
    label: str
    hit: SearchHit
    content: str
    truncated: bool


def _join_lines(parts: Sequence[str]) -> str:
    return "".join(part if part.endswith("\n") else part + "\n" for part in parts).rstrip("\n")


def merge_adjacent_text_hits(hits: Sequence[SearchHit]) -> list[SearchHit]:
    """合并同一文件里行号首尾相接的文本块。

    文档类文件按固定行数切块，一段完整的说明常被切在两个块里；如果两块都被检索到，
    合并后模型看到的是连续的上下文。代码块（函数、类）本身是完整单位，不参与合并。
    """
    by_file: dict[str, list[SearchHit]] = {}
    for hit in hits:
        if hit.kind == "text":
            by_file.setdefault(hit.rel_path, []).append(hit)

    replacement: dict[int, SearchHit] = {}
    absorbed: set[int] = set()
    for members in by_file.values():
        members.sort(key=lambda h: h.start_line)
        run: list[SearchHit] = []
        for hit in members:
            if run and hit.start_line == run[-1].end_line + 1:
                run.append(hit)
            else:
                _flush_run(run, replacement, absorbed)
                run = [hit]
        _flush_run(run, replacement, absorbed)
    return [replacement.get(hit.chunk_id, hit) for hit in hits if hit.chunk_id not in absorbed]


def _flush_run(run: list[SearchHit], replacement: dict[int, SearchHit], absorbed: set[int]) -> None:
    if len(run) < 2:
        return
    first, last = run[0], run[-1]
    content = _join_lines([h.content for h in run])
    merged = SearchHit(
        chunk_id=first.chunk_id,
        rel_path=first.rel_path,
        kind=first.kind,
        name=None,
        qualified_name=None,
        start_line=first.start_line,
        end_line=last.end_line,
        content=content,
        content_hash=hashlib.sha256(content.encode()).hexdigest(),
        docstring=None,
        score=max(h.score for h in run),
        sources=tuple(sorted({s for h in run for s in h.sources})),
    )
    replacement[first.chunk_id] = merged
    absorbed.update(h.chunk_id for h in run[1:])


def build_context(hits: Sequence[SearchHit], *, max_chars: int) -> list[ContextBlock]:
    """按检索排名依次加入代码块，直到用完 ``max_chars`` 预算。第一个代码块总会被保留。"""
    blocks: list[ContextBlock] = []
    used = 0
    for index, hit in enumerate(merge_adjacent_text_hits(hits), start=1):
        content = hit.content
        truncated = False
        if len(content) > MAX_BLOCK_CHARS:
            content = content[:MAX_BLOCK_CHARS].rstrip() + _TRUNCATED_MARK
            truncated = True
        remaining = max_chars - used
        if len(content) > remaining:
            if blocks:
                break
            # 至少给模型一条证据，哪怕放不下也截断后保留
            content = content[:remaining].rstrip() + _TRUNCATED_MARK
            truncated = True
        blocks.append(ContextBlock(f"C{index}", hit, content, truncated))
        used += len(content)
    return blocks


def render_context(blocks: Sequence[ContextBlock]) -> str:
    """把代码块渲染成提示词文本。使用四个反引号作为围栏，避免文档内容里的三个反引号提前结束代码块。"""
    parts = []
    for block in blocks:
        parts.append(
            f"[{block.label}] {block.hit.location} ({block.hit.title})\n````\n{block.content}\n````"
        )
    return "\n\n".join(parts)
