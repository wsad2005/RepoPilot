"""RRF 融合：只看排名、多路结果合并、输出稳定。"""

from __future__ import annotations

from repopilot.retrieval.fusion import RRF_K, rrf_fuse


def test_score_is_sum_of_reciprocal_ranks():
    fused = rrf_fuse({"keyword": [7], "vector": [7]})
    assert len(fused) == 1
    assert fused[0].score == 2 * (1 / (RRF_K + 1))
    assert fused[0].ranks == {"keyword": 1, "vector": 1}


def test_result_found_by_both_channels_outranks_single_channel_leader():
    # 3 在两路里都排第 2，1 只在关键词里排第 1：3 的融合得分更高
    fused = rrf_fuse({"keyword": [1, 2, 3], "vector": [4, 3]})
    order = [f.chunk_id for f in fused]
    assert order[0] == 3
    assert order[1:] == [1, 4, 2]  # 2 只在一路排第 2，低于同样只在一路但排第 1 的 1 和 4


def test_single_channel_preserves_order():
    fused = rrf_fuse({"keyword": [10, 20, 30]})
    assert [f.chunk_id for f in fused] == [10, 20, 30]
    assert [f.sources for f in fused] == [("keyword",)] * 3


def test_duplicate_in_one_channel_keeps_best_rank():
    fused = rrf_fuse({"keyword": [5, 6, 5]})
    ranks = {f.chunk_id: f.ranks for f in fused}
    assert ranks[5] == {"keyword": 1}


def test_order_follows_rank_regardless_of_input_order():
    a = rrf_fuse({"keyword": [2, 1], "vector": []})
    b = rrf_fuse({"keyword": [1, 2], "vector": []})
    # 只有一路时，名次靠前的得分更高
    assert [f.chunk_id for f in a] == [2, 1]
    assert [f.chunk_id for f in b] == [1, 2]
    # 完全相同的得分：按 id 排序，保证输出稳定
    tied = rrf_fuse({"keyword": [9, 4], "vector": [4, 9]})
    assert tied[0].score == tied[1].score
    assert [f.chunk_id for f in tied] == [4, 9]


def test_empty_input_gives_empty_output():
    assert rrf_fuse({}) == []
    assert rrf_fuse({"keyword": []}) == []
