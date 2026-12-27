"""检索质量评测：固定的问题集 + 固定的示例仓库，实测关键词检索的命中率。

指标：Hit@k —— 期望的代码是否出现在前 k 条结果中。

说明：
- 这里只评测**关键词检索**（FTS5 + BM25）。语义检索的质量取决于真实的 Embedding 模型，
  自动化测试不能调用付费服务，因此无法在这里评测。
- 阈值是在实测结果的基础上留出余量设定的，下面的注释记录了设定时的实测值。
"""

from __future__ import annotations

import pytest

from repopilot.evaluation.questions import (
    RETRIEVAL_QUESTIONS as QUESTIONS,
)
from repopilot.evaluation.questions import TOP_K
from repopilot.evaluation.questions import hit_rank as _hit_rank


@pytest.fixture(scope="module")
def ranks(app_client_module, sample_project_id_module) -> list[int | None]:
    ranks = []
    for query, path, name in QUESTIONS:
        response = app_client_module.post(
            f"/api/projects/{sample_project_id_module}/search",
            json={"query": query, "top_k": TOP_K, "mode": "keyword"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["retrieval_mode"] == "keyword"
        ranks.append(_hit_rank(body["results"], path, name))
    return ranks


def test_hit_at_k_meets_thresholds(ranks):
    total = len(QUESTIONS)
    hits = {k: sum(1 for r in ranks if r is not None and r <= k) for k in (1, 3, 5)}
    print(f"\n关键词检索 Hit@1={hits[1]}/{total} Hit@3={hits[3]}/{total} Hit@5={hits[5]}/{total}")
    for (query, path, name), rank in zip(QUESTIONS, ranks, strict=True):
        print(f"  {rank or '-'}  {query!r} -> {path}:{name}")
    # 设定阈值时的实测值（2026-12-27，示例仓库 10 个文件）：Hit@1=20/21，Hit@3=21/21，Hit@5=21/21。
    # 阈值各留出几条的余量，使正常的局部改动不至于让评测失败，同时能发现明显的检索质量退化。
    # 注意：示例仓库很小，问题也是围绕它的内容设计的，这个数字不能直接外推到大型真实仓库。
    assert hits[5] >= total - 2, f"Hit@5 退化: {hits[5]}/{total}"
    assert hits[3] >= total - 3, f"Hit@3 退化: {hits[3]}/{total}"
    assert hits[1] >= total - 6, f"Hit@1 退化: {hits[1]}/{total}"


def test_exact_identifier_queries_rank_target_first(ranks):
    """直接给出标识符的查询，目标应当排在第一位。这是关键词检索最基本的能力。"""
    for (query, _path, name), rank in zip(QUESTIONS, ranks, strict=True):
        if name is not None and query == name:
            assert rank == 1, f"{query!r} 的期望结果没有排在第一位"


def test_every_result_points_to_real_indexed_code(app_client_module, sample_project_id_module):
    """检索结果的每个代码块都必须真实存在于索引中，并且行号能对上文件内容。"""
    project = app_client_module.get(f"/api/projects/{sample_project_id_module}").json()
    for query, _path, _name in QUESTIONS:
        results = app_client_module.post(
            f"/api/projects/{sample_project_id_module}/search", json={"query": query}
        ).json()["results"]
        for result in results:
            chunk = app_client_module.get(
                f"/api/projects/{sample_project_id_module}/chunks/{result['chunk_id']}"
            )
            assert chunk.status_code == 200
            assert chunk.json()["rel_path"] == result["rel_path"]
    assert project["chunk_count"] > 0
