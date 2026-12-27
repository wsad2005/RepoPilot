"""REST API 集成测试：通过 HTTP 接口完成导入、查询、增量索引、删除的完整流程。"""

import pytest
from fastapi.testclient import TestClient

from repopilot.config import Settings
from repopilot.main import create_app


def write(root, rel, content=""):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


@pytest.fixture
def client(tmp_path):
    settings = Settings(repopilot_data_dir=tmp_path / "data", _env_file=None)
    with TestClient(create_app(settings)) as client:
        yield client


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "demo"
    write(repo, "pkg/__init__.py")
    write(
        repo,
        "pkg/auth.py",
        "import os\nfrom . import users\n\n\ndef login(user):\n    return user\n",
    )
    write(repo, "pkg/users.py", "class User:\n    def name(self):\n        return 'u'\n")
    write(repo, "README.md", "# demo\n")
    write(repo, ".env", "SECRET=1\n")
    return repo


@pytest.fixture
def project_id(client, repo):
    response = client.post("/api/projects", json={"root_path": str(repo)})
    assert response.status_code == 201, response.text
    return response.json()["id"]


# ---------- 系统接口 ----------


def test_health_and_config(client):
    health = client.get("/api/health").json()
    assert health == {
        "status": "ok",
        "version": "0.1.0",
        "schema_version": 4,  # 版本 4：新增 change_sets / change_files 表
        "retrieval_mode": "keyword",
    }
    config = client.get("/api/config").json()
    assert config["retrieval_mode"] == "keyword"
    assert not config["llm_configured"] and not config["embedding_configured"]
    assert config["llm_api_key_masked"] is None


def test_config_masks_secrets(tmp_path):
    settings = Settings(
        repopilot_data_dir=tmp_path / "d",
        _env_file=None,
        llm_api_key="sk-abcdef1234",
        llm_base_url="https://llm.example.com/v1",
        llm_model="m",
    )
    with TestClient(create_app(settings)) as client:
        config = client.get("/api/config").json()
    assert config["llm_api_key_masked"] == "****1234"
    assert "sk-abcdef1234" not in str(config)
    assert config["llm_configured"] is True


def test_frontend_static_files_are_served_at_root(client):
    index = client.get("/")
    assert index.status_code == 200 and index.headers["content-type"].startswith("text/html")
    assert "RepoPilot" in index.text
    assert client.get("/css/app.css").status_code == 200
    script = client.get("/js/app.js")
    assert script.status_code == 200 and "javascript" in script.headers["content-type"]
    # 前端只用 textContent 渲染服务端文本，不拼接 innerHTML
    assert "innerHTML" not in script.text
    # API 路由优先于静态文件挂载
    assert client.get("/api/health").status_code == 200


# ---------- 项目 ----------


def test_import_project(client, repo):
    response = client.post("/api/projects", json={"root_path": str(repo), "name": "我的项目"})
    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "我的项目"
    assert body["file_count"] == 4  # .env 被排除
    assert (
        body["chunk_count"] == 5
    )  # README、auth 头部与 login、User 类与其 name 方法；空文件不产生代码块
    assert body["trust_code_execution"] is False  # 默认不允许执行代码
    assert body["last_indexed_at"] is not None


def test_import_validates_root_path(client, repo, tmp_path):
    missing = client.post("/api/projects", json={"root_path": str(tmp_path / "nope")})
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "not_found")

    a_file = client.post("/api/projects", json={"root_path": str(repo / "README.md")})
    assert (a_file.status_code, a_file.json()["error"]["code"]) == (400, "invalid_argument")

    empty = client.post("/api/projects", json={"root_path": ""})
    assert (empty.status_code, empty.json()["error"]["code"]) == (400, "invalid_argument")
    assert empty.json()["error"]["details"]["errors"][0]["field"] == "body.root_path"


def test_import_same_directory_twice_is_rejected(client, repo, project_id):
    response = client.post("/api/projects", json={"root_path": str(repo)})
    assert (response.status_code, response.json()["error"]["code"]) == (409, "conflict")


def test_failed_import_leaves_no_project_behind(client, repo, tmp_path):
    for i in range(5):
        write(repo, f"m{i}.py")
    settings = Settings(repopilot_data_dir=tmp_path / "data2", max_files=3, _env_file=None)
    with TestClient(create_app(settings)) as limited:
        response = limited.post("/api/projects", json={"root_path": str(repo)})
    assert (response.status_code, response.json()["error"]["code"]) == (413, "too_many_files")
    with TestClient(create_app(settings)) as limited:
        # 事务已回滚：索引失败的项目不能留下空记录
        assert limited.get("/api/projects").json() == []


def test_list_get_delete_project(client, project_id):
    listed = client.get("/api/projects").json()
    assert [p["id"] for p in listed] == [project_id]
    assert client.get(f"/api/projects/{project_id}").status_code == 200

    assert client.delete(f"/api/projects/{project_id}").status_code == 204
    assert client.get("/api/projects").json() == []
    gone = client.get(f"/api/projects/{project_id}")
    assert (gone.status_code, gone.json()["error"]["code"]) == (404, "not_found")


def test_trust_can_only_be_set_explicitly(client, project_id):
    assert (
        client.post(
            f"/api/projects/{project_id}/trust", json={"trust_code_execution": True}
        ).json()["trust_code_execution"]
        is True
    )
    assert client.get(f"/api/projects/{project_id}").json()["trust_code_execution"] is True


# ---------- 索引 ----------


def test_reindex_is_incremental(client, repo, project_id):
    write(repo, "pkg/extra.py", "def extra():\n    pass\n")
    (repo / "README.md").unlink()
    body = client.post(f"/api/projects/{project_id}/reindex").json()
    assert (body["stats"]["added"], body["stats"]["removed"], body["stats"]["unchanged"]) == (
        1,
        1,
        3,
    )
    assert body["project"]["file_count"] == 4

    again = client.post(f"/api/projects/{project_id}/reindex").json()
    assert (again["stats"]["added"], again["stats"]["updated"], again["stats"]["unchanged"]) == (
        0,
        0,
        4,
    )


def test_reindex_missing_directory(client, project_id, repo):
    import shutil

    shutil.rmtree(repo)
    response = client.post(f"/api/projects/{project_id}/reindex")
    assert (response.status_code, response.json()["error"]["code"]) == (404, "not_found")


# ---------- 文件 ----------


def test_list_files_and_tree(client, project_id):
    files = client.get(f"/api/projects/{project_id}/files").json()
    assert [f["rel_path"] for f in files] == [
        "README.md",
        "pkg/__init__.py",
        "pkg/auth.py",
        "pkg/users.py",
    ]
    assert files[0]["suffix"] == ".md" and files[0]["parse_status"] == "text"
    assert len(files[0]["content_hash"]) == 64

    py_only = client.get(f"/api/projects/{project_id}/files", params={"suffix": ".py"}).json()
    assert [f["rel_path"] for f in py_only] == ["pkg/__init__.py", "pkg/auth.py", "pkg/users.py"]

    prefixed = client.get(f"/api/projects/{project_id}/files", params={"prefix": "pkg/a"}).json()
    assert [f["rel_path"] for f in prefixed] == ["pkg/auth.py"]

    tree = client.get(f"/api/projects/{project_id}/files/tree").json()
    assert tree["type"] == "dir"
    names = {c["name"]: c for c in tree["children"]}
    assert set(names) == {"README.md", "pkg"}
    pkg = names["pkg"]
    assert pkg["type"] == "dir" and {c["name"] for c in pkg["children"]} == {
        "__init__.py",
        "auth.py",
        "users.py",
    }


def test_file_content(client, project_id):
    body = client.get(
        f"/api/projects/{project_id}/files/content", params={"path": "pkg/auth.py"}
    ).json()
    assert body["parse_status"] == "ok" and body["stale"] is False
    assert body["content"].startswith("import os")


def test_file_content_rejects_unsafe_or_unindexed_paths(client, project_id, repo):
    for path in (
        "../outside.py",
        "..\\outside.py",
        "C:\\Windows\\win.ini",
        "/etc/passwd",
        "pkg/../../x",
    ):
        response = client.get(f"/api/projects/{project_id}/files/content", params={"path": path})
        assert (response.status_code, response.json()["error"]["code"]) == (
            403,
            "path_not_allowed",
        ), path

    # .env 在仓库内但未被索引，不能通过接口读取
    hidden = client.get(f"/api/projects/{project_id}/files/content", params={"path": ".env"})
    assert (hidden.status_code, hidden.json()["error"]["code"]) == (404, "not_found")

    assert (
        client.get(f"/api/projects/{project_id}/files/content", params={"path": ""}).status_code
        == 400
    )


def test_file_content_reports_stale(client, project_id, repo):
    write(repo, "pkg/auth.py", "def changed():\n    pass\n")
    body = client.get(
        f"/api/projects/{project_id}/files/content", params={"path": "pkg/auth.py"}
    ).json()
    assert body["stale"] is True


# ---------- 代码块、符号、导入 ----------


def test_chunks(client, project_id):
    listed = client.get(f"/api/projects/{project_id}/chunks", params={"file": "pkg/auth.py"}).json()
    assert [(c["kind"], c["qualified_name"]) for c in listed] == [
        ("module", "pkg.auth"),
        ("function", "pkg.auth.login"),
    ]
    assert all(c["content"] is None for c in listed)  # 列表不返回代码内容

    detail = client.get(f"/api/projects/{project_id}/chunks/{listed[1]['id']}").json()
    assert detail["content"] == "def login(user):\n    return user"
    assert (detail["start_line"], detail["end_line"], detail["rel_path"]) == (5, 6, "pkg/auth.py")

    kinds = client.get(f"/api/projects/{project_id}/chunks", params={"kind": "method"}).json()
    assert [c["qualified_name"] for c in kinds] == ["pkg.users.User.name"]

    assert client.get(f"/api/projects/{project_id}/chunks/999999").status_code == 404


def test_symbols(client, project_id):
    by_query = client.get(f"/api/projects/{project_id}/symbols", params={"q": "log"}).json()
    assert [s["qualified_name"] for s in by_query] == ["pkg.auth.login"]

    by_kind = client.get(f"/api/projects/{project_id}/symbols", params={"kind": "class"}).json()
    assert [s["name"] for s in by_kind] == ["User"]
    assert by_kind[0]["signature"] == '{"bases": []}'

    exact = client.get(f"/api/projects/{project_id}/symbols/pkg.users.User.name").json()
    assert len(exact) == 1
    assert exact[0]["content"] == "    def name(self):\n        return 'u'"  # 保留源码原始缩进

    assert client.get(f"/api/projects/{project_id}/symbols/no.such.Symbol").json() == []


def test_imports(client, project_id):
    edges = client.get(f"/api/projects/{project_id}/imports", params={"file": "pkg/auth.py"}).json()
    assert [(e["module"], e["level"], e["resolved_file"]) for e in edges] == [
        ("os", 0, None),
        ("", 1, "pkg/users.py"),
    ]
    all_edges = client.get(f"/api/projects/{project_id}/imports").json()
    assert all(e["from_file"] == "pkg/auth.py" for e in all_edges)


def test_unknown_route_and_method(client):
    assert client.get("/api/nothing").status_code == 404
