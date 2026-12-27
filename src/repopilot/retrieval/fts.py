"""FTS5 关键词检索。

设计要点：

- **查询转义**：用户输入永远不会原样拼进 MATCH 表达式。只提取标识符、数字和中日韩文字，
  每个词都用双引号包成短语，因此 ``" OR 1=1 --``、``NEAR(a b)``、``*`` 这类输入
  要么被丢弃，要么成为普通短语，不会造成语法错误，也无法改变查询逻辑。
- **OR 连接**：自然语言问题里的词很少同时出现在同一个代码块里，用 AND 会查不到任何结果。
- **停用词**：去掉 where / what / the 这类只表达语法的词，避免它们把大量无关代码块拉进结果。
- **前缀匹配**：FTS5 默认分词不拆驼峰命名，``LoginView`` 是一个词，搜 ``login`` 命中不了。
  每个词同时用 ``"login"*`` 做前缀匹配来缓解。
- **列加权**：符号名命中权重最高（8），其次是全限定名（4）、文档字符串（2）、正文（1）。
  这样搜 ``login`` 时，名为 ``login`` 的函数排在只在注释里提到 login 的代码块之前。

已知限制：默认分词器不切分中文，纯中文查询只能命中完全相同的连续文字。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from repopilot.db.fts import FTS_TABLE
from repopilot.db.models import CodeChunk, File
from repopilot.logging_config import get_logger
from repopilot.retrieval.types import SearchHit

_logger = get_logger(__name__)

# 列权重与 FTS 表的列顺序一致：name, qualified_name, docstring, content
_BM25 = f"bm25({FTS_TABLE}, 8.0, 4.0, 2.0, 1.0)"

_CJK = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_TOKEN_RE = re.compile(rf"[A-Za-z_][A-Za-z0-9_]*|\d+|[{_CJK}]+")

# 只保留纯语法词。error、bug、login 这类有实际含义的词不在其中。
STOP_WORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "am",
        "do",
        "does",
        "did",
        "how",
        "what",
        "where",
        "when",
        "why",
        "which",
        "who",
        "whom",
        "this",
        "that",
        "these",
        "those",
        "there",
        "here",
        "in",
        "on",
        "at",
        "to",
        "of",
        "for",
        "with",
        "from",
        "by",
        "and",
        "or",
        "not",
        "no",
        "can",
        "could",
        "should",
        "would",
        "may",
        "might",
        "will",
        "shall",
        "it",
        "its",
        "as",
        "if",
        "then",
        "than",
        "about",
        "into",
        "through",
        "my",
        "me",
        "i",
        "we",
        "you",
        "your",
        "our",
        "please",
        "help",
        "find",
        "show",
        "tell",
        "explain",
        "give",
        "get",
        "let",
        "us",
        "does",
        "done",
        "has",
        "have",
        "had",
    ]
)

_SELECT = text(
    f"""
    SELECT c.id, f.rel_path, c.kind, c.name, c.qualified_name, c.start_line, c.end_line,
           c.content, c.content_hash, c.docstring, {_BM25} AS rank,
           CASE WHEN :exact IS NOT NULL AND c.name = :exact COLLATE NOCASE THEN 1 ELSE 0 END
               AS exact_match
    FROM {FTS_TABLE}
    JOIN code_chunks c ON c.id = {FTS_TABLE}.rowid
    JOIN files f ON f.id = c.file_id
    WHERE {FTS_TABLE} MATCH :match AND c.project_id = :project_id
    ORDER BY exact_match DESC, rank
    LIMIT :limit
    """
)

# 合法的 Python 标识符：整条查询就是一个名字时，启用“名称完全相同优先”的排序
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# 名称与查询完全相同时叠加的排序加分。远大于 BM25 分数的常见量级，保证它排在最前，
# 同时让 score 字段与结果顺序保持一致
EXACT_NAME_BONUS = 1_000.0


@dataclass(frozen=True)
class KeywordQuery:
    """一条可执行的 FTS5 查询。"""

    # 提取出的检索词（去重、去停用词之后）
    tokens: tuple[str, ...]
    # FTS5 MATCH 表达式；没有有效检索词时为空字符串
    match: str

    @property
    def is_empty(self) -> bool:
        return not self.match


def tokenize_query(query: str) -> list[str]:
    """把自然语言查询拆成检索词：只保留能安全进入 MATCH 的词，去停用词并去重。"""
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(query):
        token = raw if _is_cjk(raw) else raw.lower()
        if token in STOP_WORDS or token in tokens:
            continue
        tokens.append(token)
    return tokens


def _is_cjk(token: str) -> bool:
    return bool(re.fullmatch(f"[{_CJK}]+", token))


def build_keyword_query(query: str) -> KeywordQuery:
    """把用户输入转换为安全的 FTS5 MATCH 表达式。"""
    tokens = tokenize_query(query)
    if not tokens:
        return KeywordQuery((), "")
    # 每个词：精确短语 或 前缀匹配。短语形式的前缀写法是 "词"*，对含下划线的标识符同样有效
    groups = [f'("{t}" OR "{t}"*)' for t in tokens]
    return KeywordQuery(tuple(tokens), " OR ".join(groups))


def keyword_search(session: Session, project_id: int, query: str, *, limit: int) -> list[SearchHit]:
    """用 FTS5 + BM25 检索一个项目，按相关度从高到低返回最多 ``limit`` 条。

    整条查询是一个合法标识符时（如 ``keyword_search``），名称与之完全相同的代码块排在最前：
    下划线会被分词成多个词，引用该符号的短代码块（例如测试函数）按 BM25 可能排到定义前面，
    而“按名字找符号时定义优先”正是用户最常见的需求。这一优先级以 ``EXACT_NAME_BONUS``
    的形式计入 ``score``，因此分数顺序与结果顺序一致。
    """
    if limit <= 0:
        return []
    kw = build_keyword_query(query)
    if kw.is_empty:
        _logger.debug("查询中没有可检索的词，跳过全文检索: %r", query)
        return []
    raw = query.strip()
    exact = raw if _IDENTIFIER.fullmatch(raw) else None
    rows = session.execute(
        _SELECT, {"match": kw.match, "project_id": project_id, "limit": limit, "exact": exact}
    ).all()
    # bm25() 返回负值，越小越相关；转成越大越靠前的分数
    return [
        SearchHit(
            chunk_id=row.id,
            rel_path=row.rel_path,
            kind=row.kind,
            name=row.name,
            qualified_name=row.qualified_name,
            start_line=row.start_line,
            end_line=row.end_line,
            content=row.content,
            content_hash=row.content_hash,
            docstring=row.docstring,
            # bm25() 返回负值，越小越相关；转成越大越靠前的分数，名称完全相同的再叠加加分
            score=-float(row.rank) + (EXACT_NAME_BONUS if row.exact_match else 0.0),
        )
        for row in rows
    ]


def load_hits(session: Session, chunk_ids: Sequence[int]) -> dict[int, SearchHit]:
    """按代码块 id 批量加载检索结果。向量检索只返回 id，需要用它取回代码内容。

    分数为 0：调用方会按排名重新赋值。id 列表为空时不查询数据库。
    """
    if not chunk_ids:
        return {}
    rows = session.execute(
        select(
            CodeChunk.id,
            File.rel_path,
            CodeChunk.kind,
            CodeChunk.name,
            CodeChunk.qualified_name,
            CodeChunk.start_line,
            CodeChunk.end_line,
            CodeChunk.content,
            CodeChunk.content_hash,
            CodeChunk.docstring,
        )
        .join(File, CodeChunk.file_id == File.id)
        .where(CodeChunk.id.in_(chunk_ids))
    ).all()
    return {
        row.id: SearchHit(
            chunk_id=row.id,
            rel_path=row.rel_path,
            kind=row.kind,
            name=row.name,
            qualified_name=row.qualified_name,
            start_line=row.start_line,
            end_line=row.end_line,
            content=row.content,
            content_hash=row.content_hash,
            docstring=row.docstring,
            score=0.0,
        )
        for row in rows
    }
