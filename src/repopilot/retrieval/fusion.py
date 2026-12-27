"""多路检索结果融合。

使用倒数排名融合（Reciprocal Rank Fusion）：只看每个结果在各路里的排名，不看原始分数。

    score(d) = Σ 1 / (k + rank_d)

BM25 分数与向量距离的量纲不同，直接加权需要针对每套模型调参，而且换模型后参数失效。
排名融合没有这个问题，也不需要训练。``k`` 取 60 是文献里的常用值：k 越大，
各名次之间的得分差距越小，融合结果越“平均”。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

RRF_K = 60


@dataclass(frozen=True)
class Fused:
    chunk_id: int
    score: float
    # 该结果出现在哪些检索通道及其名次，例如 {"keyword": 1, "vector": 3}
    ranks: Mapping[str, int]

    @property
    def sources(self) -> tuple[str, ...]:
        return tuple(sorted(self.ranks))


def rrf_fuse(rankings: Mapping[str, Sequence[int]], *, k: int = RRF_K) -> list[Fused]:
    """融合多路排名。``rankings``：``{通道名: [按相关度排序的 chunk_id 列表]}``。

    结果按融合得分从高到低排列；得分相同时，排在前面的是最好名次更高的那个，
    仍相同则按代码块 id，保证输出稳定。
    """
    scores: dict[int, float] = {}
    ranks: dict[int, dict[str, int]] = {}
    for source, chunk_ids in rankings.items():
        for rank, chunk_id in enumerate(chunk_ids, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
            # 同一通道里同一代码块只应出现一次；若重复，保留最好的名次
            existing = ranks.setdefault(chunk_id, {}).get(source)
            if existing is None or rank < existing:
                ranks[chunk_id][source] = rank
    fused = [Fused(chunk_id, score, dict(ranks[chunk_id])) for chunk_id, score in scores.items()]
    fused.sort(key=lambda f: (-f.score, min(f.ranks.values()), f.chunk_id))
    return fused
