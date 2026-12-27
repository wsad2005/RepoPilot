"""检索服务：统一入口，按配置执行关键词检索或混合检索。

“检索模式”的约定：

- 接口返回的 ``retrieval_mode`` 永远是**实际执行**的模式，而不是请求的模式。
- 请求混合检索但 Embedding 没配好，或向量检索中途失败时，退回关键词检索，
  并在 ``warnings`` 里说明原因。关键词检索不会冒充语义检索。
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import httpx
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from repopilot.config import Settings
from repopilot.db.models import Project
from repopilot.db.session import session_scope
from repopilot.exceptions import LLMError, NotFoundError, VectorStoreError
from repopilot.logging_config import get_logger
from repopilot.retrieval.embeddings import EmbeddingProvider, OpenAICompatibleEmbedding
from repopilot.retrieval.fts import build_keyword_query, keyword_search, load_hits
from repopilot.retrieval.fusion import Fused, rrf_fuse
from repopilot.retrieval.types import MODE_HYBRID, MODE_KEYWORD, MODE_VECTOR, SearchHit
from repopilot.retrieval.vector_store import VectorStore
from repopilot.retrieval.vector_sync import VectorIndexer, VectorSyncStats

_logger = get_logger(__name__)
VECTOR_DIRNAME = "chroma"

# 一条警告：(稳定的代码, 给人看的说明)
Warning = tuple[str, str]


@dataclass
class SearchResult:
    hits: list[SearchHit]
    # 实际使用的检索模式
    retrieval_mode: str
    # 调用方请求的模式（未指定时为配置的默认模式）
    requested_mode: str
    # 从查询中提取出的检索词，供界面展示“实际搜了什么”
    tokens: tuple[str, ...]
    warnings: list[Warning]


class SearchService:
    def __init__(
        self,
        settings: Settings,
        *,
        embedding_provider: EmbeddingProvider | None = None,
        vector_store: VectorStore | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self._provider = embedding_provider
        self._store = vector_store
        self._http_client = http_client

    @property
    def hybrid_enabled(self) -> bool:
        return self.settings.effective_retrieval_mode == MODE_HYBRID

    def _get_store(self) -> VectorStore:
        if self._store is None:
            self._store = VectorStore(
                self.settings.resolved_data_dir / VECTOR_DIRNAME,
                model_name=self.settings.embedding_model or "",
            )
        return self._store

    def _get_provider(self) -> EmbeddingProvider:
        if self._provider is None:
            self._provider = OpenAICompatibleEmbedding.from_settings(
                self.settings, http_client=self._http_client
            )
        return self._provider

    # ---------- 检索 ----------

    def search(
        self,
        session: Session,
        project_id: int,
        query: str,
        *,
        top_k: int | None = None,
        mode: str | None = None,
    ) -> SearchResult:
        project = session.get(Project, project_id)
        if project is None:
            raise NotFoundError(f"项目不存在: {project_id}")
        top_k = top_k or self.settings.search_top_k
        requested = mode or self.settings.effective_retrieval_mode
        warnings: list[Warning] = []

        # 多取一些候选，给融合与相邻合并留出余量
        fetch = max(top_k * 4, top_k)
        keyword_hits = keyword_search(session, project_id, query, limit=fetch)
        rankings: dict[str, list[int]] = {MODE_KEYWORD: [h.chunk_id for h in keyword_hits]}
        hits_by_id = {h.chunk_id: h for h in keyword_hits}
        # 向量检索给出的距离：chunk_id -> 余弦距离
        distances: dict[int, float] = {}

        if requested == MODE_HYBRID:
            if not self.settings.embedding_configured:
                warnings.append(
                    (
                        "embedding_not_configured",
                        "请求了混合检索，但 Embedding 服务未配置，本次仅使用关键词检索",
                    )
                )
            elif self._add_vector_results(
                session, project_id, query, fetch, rankings, hits_by_id, distances, warnings
            ):
                indexed = self._get_store().count_in_project(project_id)
                if indexed != project.chunk_count:
                    warnings.append(
                        (
                            "vector_index_stale",
                            f"向量索引不完整（{indexed}/{project.chunk_count} 个代码块已有向量），"
                            "部分相关代码可能无法被语义检索到，请重新索引该项目",
                        )
                    )

        if MODE_VECTOR in rankings:
            fused = rrf_fuse(rankings)
            retrieval_mode = MODE_HYBRID
        else:
            # 只有一路结果时不需要融合，保留 BM25 原始分数
            fused = [
                Fused(h.chunk_id, h.score, {MODE_KEYWORD: rank})
                for rank, h in enumerate(keyword_hits, start=1)
            ]
            retrieval_mode = MODE_KEYWORD
        hits = [
            replace(
                hits_by_id[f.chunk_id],
                score=f.score,
                sources=f.sources,
                distance=distances.get(f.chunk_id),
            )
            for f in fused[:top_k]
            if f.chunk_id in hits_by_id
        ]
        return SearchResult(
            hits=hits,
            retrieval_mode=retrieval_mode,
            requested_mode=requested,
            tokens=build_keyword_query(query).tokens,
            warnings=warnings,
        )

    def _add_vector_results(
        self,
        session: Session,
        project_id: int,
        query: str,
        fetch: int,
        rankings: dict[str, list[int]],
        hits_by_id: dict[int, SearchHit],
        distances: dict[int, float],
        warnings: list[Warning],
    ) -> bool:
        """执行向量检索并把结果并入 ``rankings``。失败时记录警告并返回 False。"""
        try:
            vector = self._get_provider().embed([query])[0]
            matches = self._get_store().query(
                vector,
                project_id,
                fetch,
                max_distance=self.settings.embedding_max_distance,
            )
        except (LLMError, VectorStoreError) as exc:
            _logger.warning("向量检索失败（%s），本次仅使用关键词检索", exc.code)
            warnings.append(
                ("vector_search_failed", f"向量检索失败（{exc.code}），本次仅使用关键词检索")
            )
            return False
        rankings[MODE_VECTOR] = [chunk_id for chunk_id, _ in matches]
        distances.update(dict(matches))
        missing = [chunk_id for chunk_id, _ in matches if chunk_id not in hits_by_id]
        hits_by_id.update(load_hits(session, missing))
        return True

    # ---------- 向量索引维护 ----------

    def sync_vectors(self, engine: Engine, project_id: int) -> VectorSyncStats | None:
        """在索引事务提交之后调用，让项目的向量索引与数据库一致。未启用混合检索时什么都不做。

        同步失败不会撤销已提交的代码索引：返回的统计里带有错误说明，下次重新索引会自动补齐。
        """
        if not self.hybrid_enabled:
            return None
        try:
            with session_scope(engine) as session:
                if session.get(Project, project_id) is None:
                    return None
                indexer = VectorIndexer(
                    self._get_store(),
                    self._get_provider(),
                    batch_size=self.settings.embedding_batch_size,
                )
                return indexer.sync_project(session, project_id)
        except (LLMError, VectorStoreError) as exc:
            _logger.error("向量索引同步失败 project_id=%s code=%s", project_id, exc.code)
            return VectorSyncStats(error=f"{exc.code}: {exc.message}")

    def remove_vectors(self, project_id: int) -> None:
        """删除项目的全部向量。未启用混合检索或删除失败时只记录日志，不阻断项目删除。"""
        if not self.hybrid_enabled:
            return
        try:
            self._get_store().delete_project(project_id)
        except VectorStoreError as exc:
            _logger.error("删除项目的向量索引失败 project_id=%s: %s", project_id, exc.message)
