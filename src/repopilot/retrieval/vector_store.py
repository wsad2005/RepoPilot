"""ChromaDB 向量库封装。

设计要点：

- **延迟导入**：chromadb 依赖很重（含 numpy、grpc 等），只在真正创建本类时才导入。
  不使用向量检索时，进程里完全没有它。
- **不自动向量化**：向量一律由调用方通过 EmbeddingProvider 生成后传入，集合创建时
  关闭默认的 Embedding 函数，否则 ChromaDB 会下载一个本地 ONNX 模型。
- **关闭遥测**：不向上报发送任何使用数据。
- **一个集合存所有项目**：用元数据 ``project_id`` 区分，查询时按它过滤。

每条记录：``id`` 是代码块 id（字符串），元数据含 ``project_id`` 与 ``content_hash``。
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from repopilot.exceptions import VectorStoreError
from repopilot.logging_config import get_logger

_logger = get_logger(__name__)

COLLECTION_NAME = "code_chunks"
_MODEL_KEY = "embedding_model"
# 显式指定余弦距离。不指定时向量库默认使用（平方）欧氏距离，其数值范围与含义完全不同，
# 调用方按“余弦距离”设定的相关度阈值会失去意义
_DISTANCE_METRIC = "cosine"
_METRIC_KEY = "distance_metric"
# 注意：度量的键必须写成嵌套结构 {"hnsw": {"space": ...}}。带冒号的旧式键名写在 configuration
# 里会被悄悄忽略、不报错，集合仍然使用默认度量
_CONFIGURATION = {"hnsw": {"space": _DISTANCE_METRIC}}


def _metadata(project_id: int, content_hash: str) -> dict[str, Any]:
    return {"project_id": int(project_id), "content_hash": content_hash}


def _is_dimension_error(exc: Exception) -> bool:
    """判断是否为“新向量与集合维度不一致”的错误。

    实测该错误的异常类型名不含任何提示（InvalidArgumentError），只能依据消息识别：
    ``Collection expecting embedding with dimension of 2, got 3``。
    """
    return (
        "embedding with dimension" in str(exc).lower() or "dimension" in type(exc).__name__.lower()
    )


class VectorStore:
    """按项目隔离的向量存取接口。所有方法出错时抛出 VectorStoreError。"""

    def __init__(self, persist_dir: Path, *, model_name: str) -> None:
        try:
            import chromadb
            from chromadb.config import Settings as ChromaSettings
        except ImportError as exc:  # pragma: no cover - 依赖已声明，仅防御环境异常
            raise VectorStoreError("chromadb 未安装，无法使用向量检索") from exc
        try:
            persist_dir.mkdir(parents=True, exist_ok=True)
            client = chromadb.PersistentClient(
                path=str(persist_dir), settings=ChromaSettings(anonymized_telemetry=False)
            )
            collection = self._open_collection(client, model_name)
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreError(f"向量库初始化失败: {type(exc).__name__}") from exc
        self._client = client
        self._collection = collection

    @staticmethod
    def _open_collection(client: Any, model_name: str) -> Any:
        """打开集合；集合不存在，或 Embedding 模型、距离度量与当前不一致时重新创建。"""
        import chromadb

        def create() -> Any:
            collection = client.create_collection(
                COLLECTION_NAME,
                embedding_function=None,
                metadata={_MODEL_KEY: model_name, _METRIC_KEY: _DISTANCE_METRIC},
                configuration=_CONFIGURATION,
            )
            # 配置写错时向量库不一定报错，可能只是使用默认度量。这里核对实际生效的度量
            actual = (collection.configuration or {}).get("hnsw", {}).get("space")
            if actual != _DISTANCE_METRIC:
                raise VectorStoreError(
                    f"向量库未按 {_DISTANCE_METRIC} 距离创建集合（实际为 {actual}）"
                )
            return collection

        try:
            collection = client.get_collection(COLLECTION_NAME, embedding_function=None)
        except chromadb.errors.NotFoundError:
            return create()
        except Exception as exc:
            raise VectorStoreError("打开向量集合失败") from exc
        stored_model = collection.metadata.get(_MODEL_KEY)
        stored_metric = collection.metadata.get(_METRIC_KEY)
        if stored_model == model_name and stored_metric == _DISTANCE_METRIC:
            return collection
        # 更换了 Embedding 模型或距离度量：已有向量无法与新的放在一起比较，只能清空重建
        _logger.warning(
            "向量集合需要重建（模型 %s → %s，距离 %s → %s），清空旧向量",
            stored_model,
            model_name,
            stored_metric,
            _DISTANCE_METRIC,
        )
        client.delete_collection(COLLECTION_NAME)
        return create()

    @property
    def model_name(self) -> str:
        return str(self._collection.metadata.get(_MODEL_KEY) or "")

    def hashes_in_project(self, project_id: int) -> dict[str, str]:
        """项目中已有向量的代码块：``{chunk_id: content_hash}``。"""
        try:
            result = self._collection.get(
                where={"project_id": int(project_id)}, include=["metadatas"]
            )
        except Exception as exc:
            raise VectorStoreError("读取向量索引失败") from exc
        return {
            chunk_id: str(metadata.get("content_hash") or "")
            for chunk_id, metadata in zip(result["ids"], result["metadatas"] or [], strict=True)
        }

    def count_in_project(self, project_id: int) -> int:
        try:
            result = self._collection.get(where={"project_id": int(project_id)}, include=[])
        except Exception as exc:
            raise VectorStoreError("读取向量索引失败") from exc
        return len(result["ids"])

    def upsert(
        self,
        ids: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        documents: Sequence[str],
        project_id: int,
        content_hashes: Sequence[str],
    ) -> None:
        """写入或覆盖向量。已存在的 id 会被新向量覆盖。"""
        if not ids:
            return
        if not (len(ids) == len(embeddings) == len(documents) == len(content_hashes)):
            raise ValueError("ids、embeddings、documents、content_hashes 长度必须一致")
        try:
            self._collection.upsert(
                ids=list(ids),
                embeddings=[list(vector) for vector in embeddings],
                documents=list(documents),
                metadatas=[_metadata(project_id, h) for h in content_hashes],
            )
        except Exception as exc:
            if _is_dimension_error(exc):
                raise VectorStoreError(
                    "新向量与已有索引的维度不一致：Embedding 模型的输出维度发生了变化。"
                    "请更换 EMBEDDING_MODEL 的名称（哪怕只是别名），或删除数据目录下的 chroma "
                    "文件夹后重新索引",
                    details={"error_type": type(exc).__name__},
                ) from exc
            raise VectorStoreError(f"写入向量索引失败: {type(exc).__name__}") from exc

    def delete(self, ids: Sequence[str]) -> None:
        if not ids:
            return
        try:
            self._collection.delete(ids=list(ids))
        except Exception as exc:
            raise VectorStoreError("删除向量失败") from exc

    def delete_project(self, project_id: int) -> None:
        try:
            self._collection.delete(where={"project_id": int(project_id)})
        except Exception as exc:
            raise VectorStoreError("删除项目的向量索引失败") from exc

    def query(
        self,
        embedding: Sequence[float],
        project_id: int,
        n_results: int,
        *,
        max_distance: float | None = None,
    ) -> list[tuple[int, float]]:
        """按向量相似度查询，返回 ``(chunk_id, 余弦距离)``，距离越小越相似。

        余弦距离为 1 - 余弦相似度：0 表示方向完全相同，1 表示正交（无关），最大为 2。
        向量检索总会返回最近的若干条结果，哪怕它们与查询毫不相关。
        ``max_distance`` 非空时，距离超过它的结果被丢弃。
        """
        # 多取一些候选，丢弃过远的之后才可能凑够 n_results
        fetch = n_results * 2 if max_distance is not None else n_results
        try:
            result = self._collection.query(
                query_embeddings=[list(embedding)],
                n_results=fetch,
                where={"project_id": int(project_id)},
                include=["distances"],
            )
        except Exception as exc:
            raise VectorStoreError("向量查询失败") from exc
        ids = result["ids"][0] if result["ids"] else []
        distances = result["distances"][0] if result["distances"] else []
        matches = [
            (int(chunk_id), float(distance))
            for chunk_id, distance in zip(ids, distances, strict=True)
        ]
        if max_distance is not None:
            matches = [match for match in matches if match[1] <= max_distance]
        return matches[:n_results]
