"""检索服务的集成测试：基于内容固定的示例仓库，通过真实数据库验证检索结果。"""

from __future__ import annotations

import pytest

from repopilot.db.session import session_scope
from repopilot.retrieval.fts import EXACT_NAME_BONUS, keyword_search, tokenize_query


def search(client, project_id, query, limit=5):
    engine = client.app.state.engine
    with session_scope(engine) as session:
        return keyword_search(session, project_id, query, limit=limit)


@pytest.fixture
def other_project_id(app_client, tmp_path) -> int:
    """在同一个应用（同一个数据库）里再导入一个项目，验证结果不会跨项目混入。"""
    root = tmp_path / "other"
    root.mkdir()
    (root / "other.py").write_text("def unrelated_login():\n    return 1\n", encoding="utf-8")
    r = app_client.post("/api/projects", json={"root_path": str(root)})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_exact_symbol_name_ranks_first(app_client, sample_project_id):
    hits = search(app_client, sample_project_id, "login")
    assert hits, "应至少命中 login 函数"
    top = hits[0]
    assert (top.rel_path, top.kind, top.name) == ("shop/auth.py", "function", "login")
    # login 函数位于 auth.py 第 16 行，最后一条语句 return None 在第 23 行
    assert top.location == "shop/auth.py:16-23"
    assert top.content.startswith("def login(")


def test_definition_outranks_a_shorter_test_that_mentions_the_symbol(app_client, tmp_path):
    """下划线被分词后，引用符号的短测试函数按 BM25 可能排到定义前面；名称完全相同的定义必须在前。"""
    root = tmp_path / "ranked"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pkg" / "mod.py").write_text(
        "def keyword_search(query, limit):\n"
        "    '''Search code by keyword.'''\n"
        + "".join(f"    step_{i} = compute(query, {i})\n" for i in range(12))
        + "    return step_0\n",
        encoding="utf-8",
    )
    (root / "tests" / "test_mod.py").write_text(
        "from pkg.mod import keyword_search\n\n\ndef test_keyword_search_handles_empty():\n"
        "    assert keyword_search('', 5) == []\n",
        encoding="utf-8",
    )
    project_id = app_client.post("/api/projects", json={"root_path": str(root)}).json()["id"]
    hits = search(app_client, project_id, "keyword_search")
    assert [(h.rel_path, h.name) for h in hits[:2]] == [
        ("pkg/mod.py", "keyword_search"),
        ("tests/test_mod.py", "test_keyword_search_handles_empty"),
    ]
    # 优先级以加分的形式计入 score：分数顺序与结果顺序一致
    assert hits[0].score >= EXACT_NAME_BONUS > hits[1].score
    # 大小写不同的输入同样适用
    assert search(app_client, project_id, "KEYWORD_SEARCH")[0].name == "keyword_search"


def test_docstring_mention_ranks_below_symbol_name(app_client, sample_project_id):
    hits = search(app_client, sample_project_id, "logout")
    names = [(h.name, h.kind) for h in hits]
    # 名为 logout 的函数应排在只在 README 里提到“登出”的代码块之前
    assert names[0] == ("logout", "function")


def test_snake_case_identifier_is_found(app_client, sample_project_id):
    hits = search(app_client, sample_project_id, "hash_password")
    assert hits[0].name == "hash_password"
    # 作为 login 函数体里被调用的符号，login 也应出现在结果中
    assert any(h.name == "login" for h in hits)


def test_prefix_match_reaches_camel_case_names(app_client, sample_project_id):
    names = {h.name for h in search(app_client, sample_project_id, "cart")}
    assert {"Cart", "CartItem"} <= names


def test_method_is_found_with_its_class(app_client, sample_project_id):
    hits = search(app_client, sample_project_id, "refund")
    assert hits[0].qualified_name == "shop.payments.PaymentGateway.refund"


def test_limit_is_respected(app_client, sample_project_id):
    hits = search(app_client, sample_project_id, "order", limit=2)
    assert len(hits) == 2
    assert len(search(app_client, sample_project_id, "order", limit=50)) > 2


def test_results_do_not_leak_across_projects(app_client, sample_project_id, other_project_id):
    mine = {h.rel_path for h in search(app_client, sample_project_id, "login", limit=50)}
    theirs = {h.rel_path for h in search(app_client, other_project_id, "login", limit=50)}
    assert mine and "other.py" not in mine
    assert theirs == {"other.py"}


@pytest.mark.parametrize(
    "query", ["", "???", "*", '" OR 1=1; --', "NEAR(a b)", "a NOT b", "col:val"]
)
def test_special_syntax_is_neutralised_in_execution(app_client, sample_project_id, query):
    """含 FTS5 语法符号的输入不报错，且结果与“只按提取出的普通词检索”完全一致。"""
    hits = search(app_client, sample_project_id, query)
    tokens = tokenize_query(query)
    expected = search(app_client, sample_project_id, " ".join(tokens)) if tokens else []
    assert [(h.chunk_id, h.score) for h in hits] == [(h.chunk_id, h.score) for h in expected]


def test_injection_cannot_match_everything(app_client, sample_project_id):
    project = app_client.get(f"/api/projects/{sample_project_id}").json()
    hits = search(app_client, sample_project_id, '" OR 1=1; --', limit=1000)
    # 这条注入只想提取出数字 1；它不能变成“匹配全部代码块”
    assert 0 < len(hits) < project["chunk_count"]


def test_chinese_only_query_has_documented_limitation(app_client, sample_project_id):
    # 中文不分词，查询词无法命中包含相同汉字但不连续相同的代码；这是已知限制，不是语义检索
    assert search(app_client, sample_project_id, "用户如何登录") == []
    # 只有与索引中文字完全相同的连续片段才能命中
    hits = search(app_client, sample_project_id, "用户认证")
    assert hits and all("用户认证" in h.content for h in hits)


def test_scores_are_higher_for_better_rank(app_client, sample_project_id):
    hits = search(app_client, sample_project_id, "order", limit=5)
    assert len(hits) >= 3
    scores = [h.score for h in hits]
    assert scores == sorted(scores, reverse=True)


# ---------- 检索接口（默认的关键词模式） ----------


def test_search_endpoint_returns_results_and_mode(app_client, sample_project_id):
    response = app_client.post(f"/api/projects/{sample_project_id}/search", json={"query": "login"})
    assert response.status_code == 200, response.text
    body = response.json()
    # 没有配置 Embedding：如实报告为关键词检索，没有任何“语义检索”的痕迹
    assert (body["retrieval_mode"], body["requested_mode"]) == ("keyword", "keyword")
    assert body["warnings"] == [] and body["tokens"] == ["login"]
    top = body["results"][0]
    assert (top["rel_path"], top["start_line"], top["end_line"]) == ("shop/auth.py", 16, 23)
    assert top["sources"] == ["keyword"] and top["score"] > 0
    assert set(top) == {
        "chunk_id",
        "rel_path",
        "kind",
        "name",
        "qualified_name",
        "start_line",
        "end_line",
        "content",
        "docstring",
        "score",
        "sources",
        "distance",
    }
    # 纯关键词检索没有向量距离
    assert top["distance"] is None


def test_search_endpoint_honours_top_k(app_client, sample_project_id):
    body = app_client.post(
        f"/api/projects/{sample_project_id}/search", json={"query": "order", "top_k": 3}
    ).json()
    assert len(body["results"]) == 3


def test_search_endpoint_exposes_empty_token_list_for_unsearchable_query(
    app_client, sample_project_id
):
    body = app_client.post(
        f"/api/projects/{sample_project_id}/search", json={"query": "???"}
    ).json()
    assert (body["results"], body["tokens"]) == ([], [])


def test_search_endpoint_reports_extracted_tokens(app_client, sample_project_id):
    body = app_client.post(
        f"/api/projects/{sample_project_id}/search", json={"query": "Where is the login handled?"}
    ).json()
    # 界面可以据此告诉用户：实际检索的是哪些词
    assert body["tokens"] == ["login", "handled"]


@pytest.mark.parametrize(
    "body",
    [
        {"query": ""},
        {"query": "x" * 501},
        {"query": "login", "top_k": 0},
        {"query": "login", "top_k": 51},
        {"query": "login", "mode": "semantic"},
        {},
    ],
)
def test_search_endpoint_rejects_invalid_requests(app_client, sample_project_id, body):
    response = app_client.post(f"/api/projects/{sample_project_id}/search", json=body)
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "invalid_argument"


def test_search_endpoint_returns_404_for_missing_project(app_client):
    response = app_client.post("/api/projects/9999/search", json={"query": "login"})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
