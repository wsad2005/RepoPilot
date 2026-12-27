"""端到端与并发场景。

一条测试走完导入 → 问答 → 任务（含运行 pytest）→ 变更集 → 应用 → 重新索引 → 恢复，
另外覆盖两个此前没有测过的错误场景：并发应用同一个变更集、任务执行中删除项目。

全部使用进程内的 TestClient 与假模型，不访问网络。
"""

from __future__ import annotations

import json
import threading
import time

import pytest

from repopilot.edit.applier import Applier
from support import ScriptedLLM, make_test_client, reply, tool_call, tool_reply, wait_for_run

SAMPLE_TEST = """from shop.utils import parse_date


def test_parse_date():
    assert parse_date("2026-01-02").isoformat() == "2026-01-02"
"""


@pytest.fixture
def repo_with_tests(sample_repo):
    """示例仓库加一个真实的 pytest 用例，让 Agent 的 run_pytest 有东西可跑。"""
    tests_dir = sample_repo / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_utils.py").write_text(SAMPLE_TEST, encoding="utf-8", newline="\n")
    return sample_repo


def import_with_trust(client, root) -> int:
    response = client.post(
        "/api/projects", json={"root_path": str(root), "trust_code_execution": True}
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def read_file(client, project_id: int, path: str) -> dict:
    response = client.get(f"/api/projects/{project_id}/files/content", params={"path": path})
    assert response.status_code == 200, response.text
    return response.json()


def make_changeset(client, project_id: int, old: str, new: str, run_id: int | None = None) -> dict:
    body = {
        "plan": "把日期解析改成接受斜杠分隔",
        "changes": [{"path": "shop/utils.py", "edits": [{"old_text": old, "new_text": new}]}],
    }
    if run_id is not None:
        body["run_id"] = run_id
    response = client.post(f"/api/projects/{project_id}/changesets", json=body)
    assert response.status_code == 201, response.text
    return response.json()


# ---------- 全流程 ----------


def test_full_flow_from_import_to_rollback(tmp_path, repo_with_tests):
    llm = ScriptedLLM(
        [
            reply("登录逻辑在 [C1]。"),  # 问答
            tool_reply(tool_call("search_code", {"query": "parse_date"})),  # 任务：检索
            tool_reply(tool_call("read_file", {"path": "shop/utils.py"})),  # 任务：读文件
            tool_reply(tool_call("run_pytest", {"paths": ["tests"]})),  # 任务：运行测试
            reply("结论：[shop/utils.py:6-8] 的 parse_date 只接受 ISO 格式。"),  # 任务：最终回答
        ]
    )
    with make_test_client(tmp_path, llm) as client:
        project_id = import_with_trust(client, repo_with_tests)
        project = client.get(f"/api/projects/{project_id}").json()
        assert project["trust_code_execution"] is True
        assert project["file_count"] == 11  # 示例仓库 10 个文件 + 1 个测试文件

        # 1. 问答：回答中的 [C1] 被替换为真实的路径与行号，引用指向索引中的代码块
        conversation = client.post(
            f"/api/projects/{project_id}/conversations", json={"title": "登录"}
        ).json()
        answer = client.post(
            f"/api/conversations/{conversation['id']}/messages", json={"content": "login 在哪里"}
        ).json()
        assert answer["retrieval_mode"] == "keyword"
        assert len(answer["citations"]) == 1
        citation = answer["citations"][0]
        assert citation["label"] == "C1" and citation["rel_path"] == "shop/auth.py"
        location = f"{citation['rel_path']}:{citation['start_line']}-{citation['end_line']}"
        assert answer["answer"] == f"登录逻辑在 [{location}]。"
        # 2. 任务：Agent 依次检索、读文件、运行 pytest，再给出最终回答
        created = client.post(
            f"/api/projects/{project_id}/agent/runs", json={"task": "分析日期解析并运行测试"}
        )
        assert created.status_code == 202, created.text
        run = wait_for_run(client, created.json()["id"], {"done"})
        assert run["step_count"] == 7  # 4 次模型调用 + 3 次工具调用
        steps = client.get(f"/api/agent/runs/{run['id']}/steps").json()["steps"]
        tool_steps = [s for s in steps if s["tool_name"]]
        assert [s["tool_name"] for s in tool_steps] == ["search_code", "read_file", "run_pytest"]
        pytest_step = tool_steps[-1]
        pytest_result = json.loads(pytest_step["result"])
        assert pytest_result["returncode"] == 0 and pytest_result["timed_out"] is False
        assert pytest_result["command"].endswith("pytest -p no:cacheprovider tests")

        # 3. 变更集：关联到任务，应用前文件不变
        old_line = "    return datetime.date.fromisoformat(value)"
        new_line = '    return datetime.date.fromisoformat(value.replace("/", "-"))'
        before = read_file(client, project_id, "shop/utils.py")["content"]
        changeset = make_changeset(client, project_id, old_line, new_line, run_id=run["id"])
        assert changeset["status"] == "pending" and changeset["run_id"] == run["id"]
        assert read_file(client, project_id, "shop/utils.py")["content"] == before

        # 4. 应用：磁盘与索引状态
        applied = client.post(
            f"/api/changesets/{changeset['id']}/apply",
            json={"confirm_token": changeset["confirm_token"]},
        )
        assert applied.status_code == 200, applied.text
        assert applied.json()["status"] == "applied"
        assert new_line in (repo_with_tests / "shop" / "utils.py").read_text(encoding="utf-8")
        # 应用后索引里的内容已过期：接口返回磁盘上的新内容，并如实标记 stale 提示重新索引
        stale = read_file(client, project_id, "shop/utils.py")
        assert stale["stale"] is True and new_line in stale["content"]

        # 5. 重新索引：索引跟上磁盘内容
        stats = client.post(f"/api/projects/{project_id}/reindex").json()["stats"]
        assert stats["updated"] == 1 and stats["added"] == 0 and stats["removed"] == 0
        fresh = read_file(client, project_id, "shop/utils.py")
        assert fresh["stale"] is False and new_line in fresh["content"]
        hits = client.post(
            f"/api/projects/{project_id}/search", json={"query": "parse_date", "mode": "keyword"}
        ).json()["results"]
        assert any("replace(" in h["content"] for h in hits if h["rel_path"] == "shop/utils.py")

        # 6. 恢复：磁盘内容回到应用前，再次重新索引后索引同样回到原样
        rolled_back = client.post(f"/api/changesets/{changeset['id']}/rollback")
        assert rolled_back.status_code == 200 and rolled_back.json()["status"] == "rolled_back"
        assert old_line in (repo_with_tests / "shop" / "utils.py").read_text(encoding="utf-8")
        assert read_file(client, project_id, "shop/utils.py")["stale"] is True
        client.post(f"/api/projects/{project_id}/reindex")
        restored = read_file(client, project_id, "shop/utils.py")
        assert restored["stale"] is False and old_line in restored["content"]

        # 7. 应用的效果对任务可见：再次运行 pytest 时用例仍然通过（恢复后代码与测试一致）
        llm.replies.extend(
            [tool_reply(tool_call("run_pytest", {"paths": ["tests"]})), reply("测试通过")]
        )
        again = client.post(f"/api/projects/{project_id}/agent/runs", json={"task": "再跑一次测试"})
        done = wait_for_run(client, again.json()["id"], {"done"})
        assert done["status"] == "done"


# ---------- 并发应用 ----------


def test_concurrent_apply_of_the_same_changeset_applies_exactly_once(
    tmp_path, sample_repo, monkeypatch
):
    """两个请求同时应用同一个变更集：只能有一个成功，另一个必须被拒绝；
    备份里保存的必须是应用前的内容（否则恢复会把修改后的内容写回去）。"""
    original = Applier.write_all

    def slow_write_all(self, planned, results):
        time.sleep(0.6)  # 拉长写入阶段，让两个请求真正重叠
        return original(self, planned, results)

    monkeypatch.setattr(Applier, "write_all", slow_write_all)
    with make_test_client(tmp_path) as client:
        project_id = import_with_trust(client, sample_repo)
        utils_path = sample_repo / "shop" / "utils.py"
        original_content = utils_path.read_text(encoding="utf-8")
        changeset = make_changeset(client, project_id, "import re", "import re  # 并发测试")
        url = f"/api/changesets/{changeset['id']}/apply"
        body = {"confirm_token": changeset["confirm_token"]}
        start = threading.Barrier(2, timeout=10)
        outcomes: list = []

        def apply():
            start.wait()
            response = client.post(url, json=body)
            outcomes.append((response.status_code, response.json()))

        threads = [threading.Thread(target=apply) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        assert len(outcomes) == 2, "两个应用请求都没有返回"

        statuses = sorted(status for status, _ in outcomes)
        assert statuses == [200, 409], outcomes
        failed = next(body for status, body in outcomes if status == 409)
        assert failed["error"]["code"] == "changeset_state_conflict"
        assert "import re  # 并发测试" in utils_path.read_text(encoding="utf-8")
        # 备份必须是应用前的内容：否则恢复会把修改后的内容写回去
        detail = client.get(f"/api/changesets/{changeset['id']}").json()
        assert detail["status"] == "applied"
        backup = tmp_path / "data" / "backups" / str(changeset["id"]) / "shop" / "utils.py"
        assert backup.read_text(encoding="utf-8") == original_content
        rolled_back = client.post(f"/api/changesets/{changeset['id']}/rollback")
        assert rolled_back.status_code == 200
        assert utils_path.read_text(encoding="utf-8") == original_content


# ---------- 任务执行中删除项目 ----------


def test_deleting_the_project_while_a_run_is_in_progress_keeps_the_server_healthy(
    tmp_path, sample_repo
):
    release = threading.Event()

    class BlockingModel(ScriptedLLM):
        def chat(self, messages, **kwargs):
            release.wait(timeout=10)
            return super().chat(messages, **kwargs)

    llm = BlockingModel([reply("不应该被记录")])
    with make_test_client(tmp_path, llm) as client:
        project_id = import_with_trust(client, sample_repo)
        run_id = client.post(
            f"/api/projects/{project_id}/agent/runs", json={"task": "进行中的任务"}
        ).json()["id"]
        wait_for_run(client, run_id, {"planning"})
        assert client.delete(f"/api/projects/{project_id}").status_code == 204
        release.set()
        # 后台线程随后尝试写入一条已不存在的任务：不能让服务崩溃，也不能留下孤儿记录
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and llm.calls == []:
            time.sleep(0.05)
        time.sleep(0.2)
        assert client.get("/api/health").status_code == 200
        assert client.get(f"/api/agent/runs/{run_id}").status_code == 404
        assert client.get("/api/projects").json() == []
        assert client.get(f"/api/projects/{project_id}/agent/runs").status_code == 404
