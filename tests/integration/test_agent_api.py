"""Agent 接口的集成测试：提交任务 → 轮询状态 → 增量拉取轨迹 → 取消，以及各类错误场景。

任务在真实的后台线程中执行（假模型即时回复），测试通过轮询等待终态，超时即失败。
"""

from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from repopilot.config import Settings
from repopilot.db.models import AgentRun, Project
from repopilot.db.session import session_scope
from repopilot.main import create_app
from support import ScriptedLLM, reply, tool_call, tool_reply

LOGIN_REPLY = "登录在 shop/auth.py:16-23。"


def make_client(tmp_path, llm=None, **settings_overrides) -> TestClient:
    settings = Settings(
        repopilot_data_dir=tmp_path / "data",
        _env_file=None,
        llm_api_key="sk-test",
        llm_base_url="https://llm.example.com/v1",
        llm_model="test-model",
        **settings_overrides,
    )
    return TestClient(create_app(settings, llm_client=llm))


@pytest.fixture
def agent(tmp_path, sample_repo):
    llm = ScriptedLLM([])
    with make_client(tmp_path, llm) as client:
        project_id = client.post("/api/projects", json={"root_path": str(sample_repo)}).json()["id"]
        yield client, llm, project_id


def submit(client: TestClient, project_id: int, task: str = "分析登录流程") -> dict:
    response = client.post(f"/api/projects/{project_id}/agent/runs", json={"task": task})
    assert response.status_code == 202, response.text
    return response.json()


def wait_until(client: TestClient, run_id: int, statuses: set[str], timeout: float = 10.0) -> dict:
    """轮询直到任务进入给定状态之一；超时则失败并打印最后一次状态。"""
    deadline = time.monotonic() + timeout
    body = {}
    while time.monotonic() < deadline:
        body = client.get(f"/api/agent/runs/{run_id}").json()
        if body["status"] in statuses:
            return body
        time.sleep(0.02)
    raise AssertionError(f"任务未在 {timeout} 秒内进入 {statuses}，最后状态: {body}")


# ---------- 提交与轮询 ----------


def test_submit_returns_immediately_and_the_run_completes_in_background(agent):
    client, llm, project_id = agent
    llm.replies.extend(
        [
            tool_reply(tool_call("search_code", {"query": "login"})),
            reply(LOGIN_REPLY),
        ]
    )
    created = submit(client, project_id)
    assert created["status"] == "pending" and created["step_count"] == 0
    assert created["final_answer"] is None and created["error"] is None
    assert (created["project_id"], created["task"]) == (project_id, "分析登录流程")
    assert created["created_at"] and created["started_at"] is None
    done = wait_until(client, created["id"], {"done"})
    assert done["final_answer"] == LOGIN_REPLY
    assert done["step_count"] == 3 and done["finished_at"] and done["started_at"]
    assert done["error"] is None


def test_steps_can_be_pulled_incrementally(agent):
    client, llm, project_id = agent
    llm.replies.extend(
        [
            tool_reply(tool_call("search_code", {"query": "login"})),
            tool_reply(
                tool_call("read_file", {"path": "shop/auth.py", "start_line": 16, "end_line": 23})
            ),
            reply(LOGIN_REPLY),
        ]
    )
    run_id = submit(client, project_id)["id"]
    wait_until(client, run_id, {"done"})
    first = client.get(f"/api/agent/runs/{run_id}/steps").json()
    assert [s["seq"] for s in first["steps"]] == [1, 2, 3, 4, 5]
    assert [s["state"] for s in first["steps"]] == [
        "planning",
        "tool_executing",
        "reasoning",
        "tool_executing",
        "finalizing",
    ]
    assert first["next_after"] == 5
    search_step = first["steps"][1]
    assert (search_step["tool_name"], search_step["arguments"]) == (
        "search_code",
        {"query": "login"},
    )
    assert search_step["truncated"] is False and search_step["run_id"] == run_id
    assert search_step["created_at"] and search_step["duration_ms"] >= 0
    # 增量拉取：只返回序号更大的步骤；没有新步骤时 next_after 保持不变
    page = client.get(f"/api/agent/runs/{run_id}/steps?after=2").json()
    assert [s["seq"] for s in page["steps"]] == [3, 4, 5] and page["next_after"] == 5
    empty = client.get(f"/api/agent/runs/{run_id}/steps?after=5").json()
    assert empty == {"steps": [], "next_after": 5}


def test_status_and_steps_are_visible_while_the_run_is_in_progress(tmp_path, sample_repo):
    release = threading.Event()

    class BlockingModel(ScriptedLLM):
        def chat(self, messages, **kwargs):
            release.wait(timeout=10)
            return super().chat(messages, **kwargs)

    llm = BlockingModel([tool_reply(tool_call("list_files", {"limit": 1})), reply("完成")])
    with make_client(tmp_path, llm) as client:
        project_id = client.post("/api/projects", json={"root_path": str(sample_repo)}).json()["id"]
        run_id = submit(client, project_id)["id"]
        running = wait_until(client, run_id, {"planning", "reasoning"})
        # 模型尚未回复：没有步骤，但状态已经可见
        assert running["step_count"] == 0
        assert client.get(f"/api/agent/runs/{run_id}/steps").json()["steps"] == []
        release.set()
        done = wait_until(client, run_id, {"done"})
        assert done["step_count"] == 3


# ---------- 取消 ----------


def test_cancel_stops_a_running_task_at_the_next_checkpoint(tmp_path, sample_repo):
    release = threading.Event()

    class BlockingModel(ScriptedLLM):
        def chat(self, messages, **kwargs):
            release.wait(timeout=10)
            return super().chat(messages, **kwargs)

    llm = BlockingModel([tool_reply(tool_call("list_files", {})), reply("不应该到达")])
    with make_client(tmp_path, llm) as client:
        project_id = client.post("/api/projects", json={"root_path": str(sample_repo)}).json()["id"]
        run_id = submit(client, project_id)["id"]
        wait_until(client, run_id, {"planning"})
        cancelled = client.post(f"/api/agent/runs/{run_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] in {"planning", "cancelled"}
        release.set()
        done = wait_until(client, run_id, {"cancelled"})
        assert done["error"] is None and done["finished_at"]
        # 已结束的任务不能再取消
        again = client.post(f"/api/agent/runs/{run_id}/cancel")
        assert again.status_code == 409
        assert again.json()["error"]["code"] == "conflict"
        assert again.json()["error"]["details"]["status"] == "cancelled"


def test_cancelling_a_pending_run_before_it_starts_makes_no_model_call(agent):
    client, llm, project_id = agent
    service = client.app.state.agent_service
    with session_scope(client.app.state.engine) as session:
        run = service.create_run(session, project_id, "排队中")
        run_id = run.id
    # 任务已创建但尚未交给后台线程（相当于还在排队）
    response = client.post(f"/api/agent/runs/{run_id}/cancel")
    assert response.status_code == 200 and response.json()["status"] == "cancelled"
    # 即使之后被提交执行，运行器也会看到终止状态而直接退出
    service.submit(run_id)
    body = wait_until(client, run_id, {"cancelled"})
    assert body["step_count"] == 0 and llm.calls == []


# ---------- 错误场景 ----------


def test_submitting_without_llm_configuration_is_rejected_and_creates_nothing(
    tmp_path, sample_repo
):
    settings = Settings(repopilot_data_dir=tmp_path / "data", _env_file=None)
    with TestClient(create_app(settings)) as client:
        project_id = client.post("/api/projects", json={"root_path": str(sample_repo)}).json()["id"]
        response = client.post(f"/api/projects/{project_id}/agent/runs", json={"task": "分析"})
        assert response.status_code == 400
        error = response.json()["error"]
        assert error["code"] == "llm_not_configured"
        assert set(error["details"]["missing"]) == {"LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"}
        with session_scope(client.app.state.engine) as session:
            assert session.scalars(select(AgentRun)).all() == []


def test_tool_errors_are_visible_in_the_trace_and_do_not_fail_the_run(agent):
    client, llm, project_id = agent
    llm.replies.extend([tool_reply(tool_call("nope", {})), reply("改为分析。")])
    run_id = submit(client, project_id)["id"]
    done = wait_until(client, run_id, {"done"})
    assert done["final_answer"] == "改为分析。"
    step = client.get(f"/api/agent/runs/{run_id}/steps").json()["steps"][1]
    assert step["tool_name"] == "nope"
    assert '"error_code": "unknown_tool"' in step["result"]


def test_model_failure_is_reported_with_its_code(agent):
    from repopilot.exceptions import LLMRateLimitError

    class FailingLLM:
        def chat(self, messages, **_kwargs):
            raise LLMRateLimitError("限流", details={"status_code": 429})

    client, _llm, _project_id = agent
    client.app.state.agent_service._llm = FailingLLM()
    run_id = submit(client, _project_id)["id"]
    done = wait_until(client, run_id, {"failed"})
    assert done["error"] == {"code": "llm_rate_limited", "message": "限流"}
    assert done["final_answer"] is None


@pytest.mark.parametrize("task", ["", "   ", "x" * 8001])
def test_invalid_task_is_rejected(agent, task):
    client, _llm, project_id = agent
    response = client.post(f"/api/projects/{project_id}/agent/runs", json={"task": task})
    assert response.status_code == 400 and response.json()["error"]["code"] == "invalid_argument"


def test_missing_project_returns_404(agent):
    client, _llm, _project_id = agent
    assert client.post("/api/projects/9999/agent/runs", json={"task": "x"}).status_code == 404


def test_missing_run_returns_404_everywhere(agent):
    client, _llm, _project_id = agent
    assert client.get("/api/agent/runs/9999").status_code == 404
    assert client.get("/api/agent/runs/9999/steps").status_code == 404
    assert client.post("/api/agent/runs/9999/cancel").status_code == 404
    assert client.get("/api/agent/runs/9999/steps?after=-1").status_code == 400


def test_deleting_project_removes_its_runs(agent):
    client, llm, project_id = agent
    llm.replies.append(reply("完成"))
    run_id = submit(client, project_id)["id"]
    wait_until(client, run_id, {"done"})
    assert client.delete(f"/api/projects/{project_id}").status_code == 204
    assert client.get(f"/api/agent/runs/{run_id}").status_code == 404


# ---------- 服务重启 ----------


def test_runs_interrupted_by_a_restart_are_marked_failed(tmp_path, sample_repo):
    settings = Settings(repopilot_data_dir=tmp_path / "data", _env_file=None)
    with TestClient(create_app(settings)) as client:
        project_id = client.post("/api/projects", json={"root_path": str(sample_repo)}).json()["id"]
        with session_scope(client.app.state.engine) as session:
            session.get(Project, project_id)
            session.add_all(
                [
                    AgentRun(project_id=project_id, task="运行中", status="tool_executing"),
                    AgentRun(project_id=project_id, task="排队中", status="pending"),
                    AgentRun(
                        project_id=project_id, task="已完成", status="done", final_answer="ok"
                    ),
                ]
            )
    # 重新启动同一个数据目录
    with TestClient(create_app(settings)) as client:
        with session_scope(client.app.state.engine) as session:
            runs = {
                r.task: (r.status, r.error, r.finished_at)
                for r in session.scalars(select(AgentRun))
            }
        assert runs["已完成"] == ("done", None, None)
        for task in ("运行中", "排队中"):
            status, error, finished_at = runs[task]
            assert status == "failed" and finished_at
            assert '"code": "interrupted"' in error
