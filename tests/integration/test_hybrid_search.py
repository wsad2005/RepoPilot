"""混合检索的集成测试：真实 ChromaDB + 确定性离线 Embedding。

这里验证的是向量链路的机制：同步对账、两路融合、模式如实返回、失败时的降级。
不代表真实 Embedding 模型的语义检索质量（那需要真实服务，无法在自动化测试中付费调用）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from repopilot.config import Settings
from repopilot.exceptions import VectorStoreError
from repopilot.main import create_app
from repopilot.retrieval.vector_store import VectorStore
from support import HashEmbedding

EMBEDDING_MODEL = HashEmbedding.model_name


@dataclass
class Hybrid:
    client: TestClient
    provider: HashEmbedding
    store: VectorStore


@pytest.fixture
def hybrid(tmp_path, sample_repo) -> Hybrid:
    settings = Settings(
        repopilot_data_dir=tmp_path / "data",
        _env_file=None,
        retrieval_mode="hybrid",
        embedding_api_key="sk-test",
        embedding_base_url="https://embed.example.com/v1",
        embedding_model=EMBEDDING_MODEL,
    )
    store = VectorStore(Path(settings.resolved_data_dir) / "chroma", model_name=EMBEDDING_MODEL)
    provider = HashEmbedding()
    with TestClient(
        create_app(settings, embedding_provider=provider, vector_store=store)
    ) as client:
        yield Hybrid(client, provider, store)


def import_repo(h: Hybrid, root: Path) -> dict:
    response = h.client.post("/api/projects", json={"root_path": str(root)})
    assert response.status_code == 201, response.text
    return response.json()


def search(h: Hybrid, project_id: int, query: str, **body):
    response = h.client.post(f"/api/projects/{project_id}/search", json={"query": query, **body})
    assert response.status_code == 200, response.text
    return response.json()


def chunks_in(h: Hybrid, project_id: int, rel_path: str) -> int:
    response = h.client.get(f"/api/projects/{project_id}/chunks", params={"file": rel_path})
    assert response.status_code == 200
    return len(response.json())


# ---------- 向量同步（在导入与重新索引时进行） ----------


def test_import_builds_vectors_for_every_chunk(hybrid, sample_repo):
    project = import_repo(hybrid, sample_repo)
    sync = project["vector_sync"]
    assert sync["error"] is None
    assert sync["embedded"] == project["chunk_count"]
    assert (sync["removed"], sync["unchanged"]) == (0, 0)
    assert hybrid.store.count_in_project(project["id"]) == project["chunk_count"]


def test_reindex_without_changes_embeds_nothing(hybrid, sample_repo):
    project = import_repo(hybrid, sample_repo)
    response = hybrid.client.post(f"/api/projects/{project['id']}/reindex").json()
    sync = response["vector_sync"]
    assert (sync["embedded"], sync["removed"]) == (0, 0)
    assert sync["unchanged"] == project["chunk_count"]


def test_changed_file_only_embeds_chunks_whose_content_changed(hybrid, sample_repo):
    project = import_repo(hybrid, sample_repo)
    utils = sample_repo / "shop" / "utils.py"
    before = chunks_in(hybrid, project["id"], "shop/utils.py")
    utils.write_text(
        utils.read_text(encoding="utf-8") + "\n\ndef now():\n    return 1\n", encoding="utf-8"
    )
    response = hybrid.client.post(f"/api/projects/{project['id']}/reindex").json()
    after = chunks_in(hybrid, project["id"], "shop/utils.py")
    sync = response["vector_sync"]
    # 同步按内容哈希判断：文件里原有的函数没有变化，不会重复调用 Embedding，只有新增的函数被处理
    assert (sync["embedded"], sync["removed"]) == (1, 0)
    # unchanged 统计的是整个项目里内容未变化的代码块，即修改前的全部代码块
    assert sync["unchanged"] == project["chunk_count"]
    assert hybrid.store.count_in_project(project["id"]) == after + project["chunk_count"] - before


def test_reused_chunk_id_with_new_content_is_re_embedded(hybrid, sample_repo):
    project = import_repo(hybrid, sample_repo)
    slugify = hybrid.client.get(
        f"/api/projects/{project['id']}/symbols", params={"q": "slugify"}
    ).json()[0]
    stored_before = hybrid.store.hashes_in_project(project["id"])[str(slugify["id"])]
    utils = sample_repo / "shop" / "utils.py"
    utils.write_text(
        utils.read_text(encoding="utf-8").replace("return re.sub", "return 'x' or re.sub"),
        encoding="utf-8",
    )
    hybrid.client.post(f"/api/projects/{project['id']}/reindex")
    slugify_after = hybrid.client.get(
        f"/api/projects/{project['id']}/symbols", params={"q": "slugify"}
    ).json()[0]
    stored_after = hybrid.store.hashes_in_project(project["id"])[str(slugify_after["id"])]
    if slugify_after["id"] == slugify["id"]:
        # SQLite 可能复用被删除代码块的 id：id 相同但内容变了，向量必须重新生成
        assert stored_after != stored_before
        assert stored_after == slugify_after["content_hash"]
    else:
        assert stored_after == slugify_after["content_hash"]
        assert str(slugify["id"]) not in hybrid.store.hashes_in_project(project["id"])


def test_deleted_file_removes_its_vectors(hybrid, sample_repo):
    project = import_repo(hybrid, sample_repo)
    removed = chunks_in(hybrid, project["id"], "shop/payments.py")
    (sample_repo / "shop" / "payments.py").unlink()
    sync = hybrid.client.post(f"/api/projects/{project['id']}/reindex").json()["vector_sync"]
    assert sync["removed"] == removed
    assert hybrid.store.count_in_project(project["id"]) == project["chunk_count"] - removed


def test_embedding_failure_during_import_keeps_code_index_and_reports_error(hybrid, sample_repo):
    hybrid.provider.failing = True
    project = import_repo(hybrid, sample_repo)
    # 代码索引已经提交，不受向量同步失败影响
    assert project["file_count"] > 0
    assert "llm_rate_limited" in project["vector_sync"]["error"]
    # 恢复后重新索引（代码未变化）即可补齐向量
    hybrid.provider.failing = False
    sync = hybrid.client.post(f"/api/projects/{project['id']}/reindex").json()["vector_sync"]
    assert sync["error"] is None and sync["embedded"] == project["chunk_count"]


def test_deleting_project_removes_its_vectors(hybrid, sample_repo):
    project = import_repo(hybrid, sample_repo)
    response = hybrid.client.delete(f"/api/projects/{project['id']}")
    assert response.status_code == 204
    assert hybrid.store.count_in_project(project["id"]) == 0


# ---------- 混合检索 ----------


def test_search_reports_hybrid_and_merges_both_channels(hybrid, sample_repo):
    pid = import_repo(hybrid, sample_repo)["id"]
    body = search(hybrid, pid, "login")
    assert (body["retrieval_mode"], body["requested_mode"]) == ("hybrid", "hybrid")
    assert body["warnings"] == []
    assert body["tokens"] == ["login"]
    top = body["results"][0]
    assert (top["rel_path"], top["name"]) == ("shop/auth.py", "login")
    assert top["sources"] == ["keyword", "vector"]
    # 向量命中带有余弦距离，供用户用实际模型校准距离上限
    assert 0.0 <= top["distance"] <= 0.75


def test_vector_channel_can_find_what_keyword_search_cannot(hybrid, sample_repo):
    pid = import_repo(hybrid, sample_repo)["id"]
    # 文件路径不进入全文索引，所以关键词检索找不到 README；而 Embedding 的输入包含文件路径
    keyword_only = search(hybrid, pid, "readme", mode="keyword")
    assert keyword_only["retrieval_mode"] == "keyword" and keyword_only["results"] == []
    body = search(hybrid, pid, "readme")
    assert body["retrieval_mode"] == "hybrid"
    assert body["results"], "向量检索应能通过文件路径找到 README"
    assert body["results"][0]["rel_path"] == "README.md"
    assert body["results"][0]["sources"] == ["vector"]


def test_requesting_keyword_mode_in_hybrid_setup_skips_vectors(hybrid, sample_repo):
    pid = import_repo(hybrid, sample_repo)["id"]
    hybrid.provider.requests = 0
    body = search(hybrid, pid, "login", mode="keyword")
    assert body["retrieval_mode"] == "keyword"
    assert all(r["sources"] == ["keyword"] and r["distance"] is None for r in body["results"])
    assert hybrid.provider.requests == 0  # 没有调用 Embedding


def test_vector_failure_falls_back_to_keyword_with_warning(hybrid, sample_repo):
    pid = import_repo(hybrid, sample_repo)["id"]
    hybrid.provider.failing = True
    body = search(hybrid, pid, "login")
    assert body["retrieval_mode"] == "keyword"  # 如实报告：本次没有用到向量
    assert [w["code"] for w in body["warnings"]] == ["vector_search_failed"]
    assert body["results"][0]["name"] == "login"


def test_incomplete_vector_index_is_reported(hybrid, sample_repo):
    project = import_repo(hybrid, sample_repo)
    hybrid.store.delete_project(project["id"])
    body = search(hybrid, project["id"], "login")
    codes = [w["code"] for w in body["warnings"]]
    assert "vector_index_stale" in codes
    assert "0/" in next(w["message"] for w in body["warnings"] if w["code"] == "vector_index_stale")


def test_keyword_setup_falls_back_when_hybrid_is_requested(tmp_path, sample_repo):
    settings = Settings(repopilot_data_dir=tmp_path / "data", _env_file=None)
    with TestClient(create_app(settings)) as client:
        response = client.post("/api/projects", json={"root_path": str(sample_repo)})
        project = response.json()
        assert project["vector_sync"] is None  # 未启用混合检索，不做向量同步
        body = client.post(
            f"/api/projects/{project['id']}/search",
            json={"query": "login", "mode": "hybrid"},
        ).json()
    assert (body["retrieval_mode"], body["requested_mode"]) == ("keyword", "hybrid")
    assert [w["code"] for w in body["warnings"]] == ["embedding_not_configured"]
    assert body["results"][0]["name"] == "login"


def test_unrelated_query_gets_no_pseudo_evidence_from_vectors(hybrid, sample_repo):
    """向量检索总会返回“最近”的结果，哪怕毫不相关；距离上限必须把这些结果挡掉。"""
    pid = import_repo(hybrid, sample_repo)["id"]
    body = search(hybrid, pid, "zzzz_no_such_symbol_zzzz")
    # 关键词检索没有命中，向量检索的“最近”结果全部超过距离上限：不提供任何伪证据
    assert body["results"] == []
    assert body["tokens"] == ["zzzz_no_such_symbol_zzzz"]


def test_distance_threshold_is_applied_by_the_store(tmp_path):
    store = VectorStore(tmp_path / "chroma", model_name="model-a")
    store.upsert(
        ids=["1", "2"],
        embeddings=[[1.0, 0.0], [0.0, 1.0]],
        documents=["a", "b"],
        project_id=1,
        content_hashes=["h1", "h2"],
    )
    assert [c for c, _ in store.query([1.0, 0.0], project_id=1, n_results=5)] == [1, 2]
    near = store.query([1.0, 0.0], project_id=1, n_results=5, max_distance=0.75)
    assert [c for c, _ in near] == [1]  # 正交的 2 号距离为 1.0，超过上限
    exact = store.query([0.0, 1.0], project_id=1, n_results=5, max_distance=0.0)
    assert [c for c, _ in exact] == [2]


def test_collection_uses_cosine_distance(tmp_path):
    store = VectorStore(tmp_path / "chroma", model_name="model-a")
    store.upsert(
        ids=["1", "2"],
        embeddings=[[1.0, 0.0], [1.0, 1.0]],
        documents=["a", "b"],
        project_id=1,
        content_hashes=["h1", "h2"],
    )
    # 余弦距离：[1,0] 与 [1,1] 为 1 - 1/√2 ≈ 0.293。若向量库用的是默认的欧氏距离，这里会是 1.0
    matches = dict(store.query([1.0, 0.0], project_id=1, n_results=2))
    assert matches[1] == pytest.approx(0.0, abs=1e-6)
    assert matches[2] == pytest.approx(1 - 2**-0.5, abs=1e-3)


def test_collection_created_with_wrong_metric_is_rebuilt(tmp_path):
    import chromadb
    from chromadb.config import Settings as ChromaSettings

    persist = tmp_path / "chroma"
    persist.mkdir()
    # 模拟早期版本留下的集合：没有记录距离度量，使用向量库的默认度量
    legacy = chromadb.PersistentClient(
        path=str(persist), settings=ChromaSettings(anonymized_telemetry=False)
    ).create_collection("code_chunks", embedding_function=None, metadata={"embedding_model": "m"})
    legacy.add(ids=["1"], embeddings=[[1.0, 0.0]], metadatas=[{"project_id": 1}])
    store = VectorStore(persist, model_name="m")
    assert store.count_in_project(1) == 0  # 旧向量无法与新度量比较，已清空


# ---------- 向量库本身 ----------


def test_store_round_trip_and_model_change(tmp_path):
    store = VectorStore(tmp_path / "chroma", model_name="model-a")
    store.upsert(
        ids=["1", "2"],
        embeddings=[[1.0, 0.0], [0.0, 1.0]],
        documents=["a", "b"],
        project_id=1,
        content_hashes=["h1", "h2"],
    )
    store.upsert(
        ids=["3"], embeddings=[[1.0, 1.0]], documents=["c"], project_id=2, content_hashes=["h3"]
    )
    assert store.count_in_project(1) == 2 and store.count_in_project(2) == 1
    assert store.hashes_in_project(1) == {"1": "h1", "2": "h2"}
    matches = store.query([1.0, 0.0], project_id=1, n_results=5)
    assert [chunk_id for chunk_id, _ in matches] == [1, 2]
    # 查询只返回指定项目内的结果
    assert [chunk_id for chunk_id, _ in store.query([1.0, 0.0], project_id=2, n_results=5)] == [3]
    # 覆盖写入：同一 id 换成新的哈希
    store.upsert(
        ids=["1"], embeddings=[[0.0, 1.0]], documents=["a2"], project_id=1, content_hashes=["h1b"]
    )
    assert store.hashes_in_project(1)["1"] == "h1b"
    store.delete(["2"])
    assert store.count_in_project(1) == 1
    store.delete_project(1)
    assert store.count_in_project(1) == 0 and store.count_in_project(2) == 1

    # 更换 Embedding 模型后重新打开：旧向量与新模型不在同一空间，被清空
    reopened = VectorStore(tmp_path / "chroma", model_name="model-b")
    assert reopened.model_name == "model-b"
    assert reopened.count_in_project(2) == 0


def test_store_rejects_mismatched_lengths(tmp_path):
    store = VectorStore(tmp_path / "chroma", model_name="model-a")
    with pytest.raises(ValueError):
        store.upsert(
            ids=["1", "2"],
            embeddings=[[1.0]],
            documents=["a", "b"],
            project_id=1,
            content_hashes=["h1", "h2"],
        )


def test_dimension_change_of_same_named_model_is_explained(tmp_path):
    store = VectorStore(tmp_path / "chroma", model_name="model-a")
    store.upsert(
        ids=["1"],
        embeddings=[[1.0, 0.0]],
        documents=["a"],
        project_id=1,
        content_hashes=["h1"],
    )
    with pytest.raises(VectorStoreError) as info:
        store.upsert(
            ids=["2"],
            embeddings=[[1.0, 0.0, 0.0]],  # 同名模型输出了不同维度的向量
            documents=["b"],
            project_id=1,
            content_hashes=["h2"],
        )
    assert "维度" in info.value.message and "chroma" in info.value.message
