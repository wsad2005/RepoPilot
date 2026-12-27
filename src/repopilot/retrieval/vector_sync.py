"""向量索引同步：让向量库与数据库中的代码块保持一致。

采用“对账”而不是“记录增量”：每次都比较数据库里的代码块与向量库里已有的记录
（按代码块 id 和内容哈希），只为缺失或内容已变化的代码块生成向量，并删除已不存在的记录。

这样做的原因：向量库与 SQLite 之间没有事务，写入可能中途失败（网络错误、服务限流）。
对账是幂等的：失败后只要再同步一次，就会自动补齐，不需要知道上次停在哪里。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from repopilot.db.models import CodeChunk, File
from repopilot.retrieval.embeddings import EmbeddingProvider, embedding_input
from repopilot.retrieval.vector_store import VectorStore


@dataclass
class VectorSyncStats:
    # 本次新生成向量的代码块数
    embedded: int = 0
    # 已不存在的代码块，其向量被删除的数量
    removed: int = 0
    # 已有向量且内容未变化，被跳过的数量
    unchanged: int = 0
    # 同步出错时的错误说明；为空表示成功
    error: str | None = None


class VectorIndexer:
    def __init__(self, store: VectorStore, provider: EmbeddingProvider, *, batch_size: int = 64):
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        self.store = store
        self.provider = provider
        self.batch_size = batch_size

    def sync_project(self, session: Session, project_id: int) -> VectorSyncStats:
        """让项目的向量索引与数据库一致。可能调用 Embedding 接口，耗时取决于待同步数量。"""
        rows = session.execute(
            select(
                CodeChunk.id,
                CodeChunk.content_hash,
                CodeChunk.kind,
                CodeChunk.name,
                CodeChunk.docstring,
                CodeChunk.content,
                File.rel_path,
            )
            .join(File, CodeChunk.file_id == File.id)
            .where(CodeChunk.project_id == project_id)
        ).all()

        stored = self.store.hashes_in_project(project_id)
        stats = VectorSyncStats()
        pending = []
        for row in rows:
            stored_hash = stored.get(str(row.id))
            if stored_hash == row.content_hash:
                stats.unchanged += 1
            else:
                # 不在向量库里，或内容已变化（代码块被修改后 id 不变而哈希变化）
                pending.append(row)
        current_ids = {str(row.id) for row in rows}
        obsolete = [chunk_id for chunk_id in stored if chunk_id not in current_ids]

        if obsolete:
            self.store.delete(obsolete)
            stats.removed = len(obsolete)
        for start in range(0, len(pending), self.batch_size):
            batch = pending[start : start + self.batch_size]
            vectors = self.provider.embed(
                [
                    embedding_input(row.rel_path, row.kind, row.name, row.docstring, row.content)
                    for row in batch
                ]
            )
            self.store.upsert(
                ids=[str(row.id) for row in batch],
                embeddings=vectors,
                documents=[row.content for row in batch],
                project_id=project_id,
                content_hashes=[row.content_hash for row in batch],
            )
            stats.embedded += len(batch)
        return stats

    def remove_project(self, project_id: int) -> None:
        self.store.delete_project(project_id)
