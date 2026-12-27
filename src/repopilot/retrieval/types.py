"""检索相关的数据结构。"""

from __future__ import annotations

from dataclasses import dataclass

# 实际执行的检索模式。接口返回的永远是实际结果，而不是用户请求的模式。
MODE_KEYWORD = "keyword"
MODE_HYBRID = "hybrid"
# 检索通道名：混合检索由关键词与向量两路组成
MODE_VECTOR = "vector"


@dataclass(frozen=True)
class SearchHit:
    """一条检索结果，对应一个代码块。"""

    chunk_id: int
    rel_path: str
    kind: str
    name: str | None
    qualified_name: str | None
    start_line: int
    end_line: int
    content: str
    content_hash: str
    docstring: str | None
    # 排序分，越大越靠前。不同来源的分数量纲不同，只在同一来源内可比较
    score: float
    # 结果来自哪些检索通道：keyword / vector
    sources: tuple[str, ...] = (MODE_KEYWORD,)
    # 向量检索给出的余弦距离（0 到 2，越小越相似）；没有经过向量检索的结果为 None。
    # 公开这个值是为了让用户能用实际的 Embedding 模型校准距离上限
    distance: float | None = None

    @property
    def location(self) -> str:
        """``path:start-end`` 形式的位置描述，供界面与提示词使用。"""
        return f"{self.rel_path}:{self.start_line}-{self.end_line}"

    @property
    def title(self) -> str:
        """符号标题，例如 ``function login``；文本块没有名称时给出文件名。"""
        if self.name:
            return f"{self.kind} {self.name}"
        return f"{self.kind} ({self.rel_path})"
