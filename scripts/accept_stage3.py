"""阶段 3 验收：对真实仓库（RepoPilot 自身源码）提交研发任务，观察 Agent 自主调用工具的完整过程。

不调用付费模型：本地启动一个按剧本回复的假模型服务（OpenAI 兼容接口）。它根据对话里已有的
工具结果决定下一步（检索 → 阅读文件 → 查引用 → 最终回答），因此 Agent 走的是真实的
HTTP 传输、tool_calls 解析、工具执行与轨迹持久化链路。假服务不具备语言理解能力，
回答内容是按模板拼出来的，这里的验收只证明程序行为正确。

运行：``.venv\\Scripts\\python.exe scripts\\accept_stage3.py``
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastapi.testclient import TestClient

from repopilot.config import Settings
from repopilot.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_TOOLS = [
    "list_files",
    "search_code",
    "read_file",
    "get_symbol",
    "search_references",
    "get_project_structure",
    "run_pytest",
    "run_ruff",
    "get_git_diff",
]


# ---------- 假模型服务 ----------


class FakeModel:
    """按“对话里已有多少条工具结果”决定回复的假模型。"""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.lock = threading.Lock()

    def respond(self, body: dict) -> dict:
        with self.lock:
            self.requests.append(body)
        messages = body["messages"]
        tool_messages = [m for m in messages if m.get("role") == "tool"]
        task = next(m["content"] for m in messages if m["role"] == "user")
        if task.startswith("[slow]"):
            time.sleep(3)
        if task.startswith("[unknown]"):
            if not tool_messages:
                return tool_response("delete_everything", {})
            return final_response("没有 delete_everything 这个工具，我改用只读工具分析。")
        if task.startswith("[pytest]"):
            if not tool_messages:
                return tool_response("run_pytest", {"paths": ["tests/unit/test_config.py"]})
            result = json.loads(tool_messages[-1]["content"])
            return final_response(
                f"结论：无法运行测试（{result['error_code']}），改为直接阅读代码。"
            )
        if task.startswith("[pytest-real]"):
            if not tool_messages:
                # 不额外加 -q：被测仓库的 pyproject 已含 addopts=-q，再叠加会变成 -qq 而省略汇总行
                return tool_response("run_pytest", {"paths": ["tests/unit/test_config.py"]})
            result = json.loads(tool_messages[-1]["content"])
            summary = next(
                (line for line in reversed(result["stdout"].splitlines()) if "passed" in line),
                result["stdout"][-80:],
            )
            return final_response(
                f"结论：测试通过（退出码 {result['returncode']}）。"
                f"依据：{summary.strip()}。建议：无。"
            )
        if task.startswith("[badargs]"):
            if len(tool_messages) < 2:
                # 第一次参数不合法，第二次修正
                if not tool_messages:
                    return tool_response("read_file", {"path": 123})
                return tool_response(
                    "read_file",
                    {"path": "src/repopilot/retrieval/fts.py", "start_line": 170, "end_line": 190},
                )
            return final_response("修正参数后读取成功。")

        if not tool_messages:
            return tool_response("search_code", {"query": "keyword_search"})
        if len(tool_messages) == 1:
            first = json.loads(tool_messages[0]["content"])["results"][0]
            return tool_response(
                "read_file",
                {
                    "path": first["path"],
                    "start_line": first["start_line"],
                    "end_line": first["end_line"],
                },
            )
        if len(tool_messages) == 2:
            return tool_response("search_references", {"symbol": "keyword_search"})
        search = json.loads(tool_messages[0]["content"])["results"][0]
        refs = json.loads(tool_messages[2]["content"])
        locations = ", ".join(
            f"{u['file']}:{u['start_line']}-{u['end_line']}" for u in refs["usages"][:3]
        )
        return final_response(
            "结论：keyword_search 定义在 "
            f"{search['path']}:{search['start_line']}-{search['end_line']}。\n"
            f"依据：全文检索在提取不到有效检索词时直接返回空列表；引用位置包括 {locations}。\n"
            "建议：无。"
        )


def tool_response(name: str, arguments: dict) -> dict:
    return {
        "id": "chatcmpl-fake",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"call_{name}",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 120, "completion_tokens": 30},
    }


def final_response(content: str) -> dict:
    return {
        "id": "chatcmpl-fake",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 150, "completion_tokens": 40},
    }


def start_fake_model() -> tuple[ThreadingHTTPServer, FakeModel]:
    model = FakeModel()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            if self.headers.get("Authorization") != "Bearer sk-acceptance":
                self.send_error(401)
                return
            payload = json.dumps(model.respond(body), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, model


# ---------- 验收流程 ----------


def make_client(data_dir: Path, port: int) -> TestClient:
    settings = Settings(
        repopilot_data_dir=data_dir,
        _env_file=None,
        llm_api_key="sk-acceptance",
        llm_base_url=f"http://127.0.0.1:{port}/v1",
        llm_model="fake-model",
        llm_timeout_seconds=30,
        llm_max_retries=0,
    )
    return TestClient(create_app(settings))


def wait_until(client: TestClient, run_id: int, statuses: set[str], timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    body = {}
    while time.monotonic() < deadline:
        body = client.get(f"/api/agent/runs/{run_id}").json()
        if body["status"] in statuses:
            return body
        time.sleep(0.05)
    raise AssertionError(f"任务未在 {timeout} 秒内结束，最后状态: {body}")


def print_trace(client: TestClient, run_id: int) -> list[dict]:
    """像前端一样按 after 增量拉取轨迹并打印。"""
    steps: list[dict] = []
    after = 0
    while True:
        page = client.get(f"/api/agent/runs/{run_id}/steps", params={"after": after}).json()
        steps.extend(page["steps"])
        if page["next_after"] == after:
            break
        after = page["next_after"]
    for step in steps:
        if step["tool_name"]:
            summary = json.dumps(step["arguments"], ensure_ascii=False)
            outcome = (step["result"] or "")[:70].replace("\n", " ")
            print(
                f"  #{step['seq']} [{step['state']}] {step['tool_name']}({summary}) -> {outcome}…"
            )
        else:
            summary = json.loads(step["result"]) if step["result"] else {}
            calls = [c["name"] for c in summary.get("tool_calls", [])]
            content = (summary.get("content") or "")[:60].replace("\n", " ")
            timing = f"{step['duration_ms']} ms"
            print(f"  #{step['seq']} [{step['state']}] 模型: {calls or content} ({timing})")
    return steps


def scenario_analysis(client: TestClient, project_id: int, model: FakeModel) -> None:
    print("\n[场景 1] 研发任务：Agent 自主选择工具完成分析")
    task = "分析 keyword_search 为什么在查询只有停用词时返回空结果，并列出它的引用位置。"
    run = client.post(f"/api/projects/{project_id}/agent/runs", json={"task": task})
    assert run.status_code == 202, run.text
    run_id = run.json()["id"]
    assert run.json()["status"] == "pending"
    done = wait_until(client, run_id, {"done", "failed", "timeout", "max_steps"})
    steps = print_trace(client, run_id)
    print(f"  最终回答: {done['final_answer']}")
    assert done["status"] == "done", done
    assert [s["tool_name"] for s in steps if s["tool_name"]] == [
        "search_code",
        "read_file",
        "search_references",
    ]
    assert "retrieval/fts.py" in done["final_answer"]
    # 模型服务看到了工具定义与逐轮增长的对话
    assert [t["function"]["name"] for t in model.requests[0]["tools"]] == EXPECTED_TOOLS
    assert model.requests[0]["messages"][0]["role"] == "system"
    assert len(model.requests[1]["messages"]) == len(model.requests[0]["messages"]) + 2
    assert model.requests[-1]["messages"][-1]["role"] == "tool"


def scenario_unknown_tool(client: TestClient, project_id: int) -> None:
    print("\n[场景 2] 异常可控：模型请求了不存在的工具")
    run_id = client.post(
        f"/api/projects/{project_id}/agent/runs", json={"task": "[unknown] 试试看"}
    ).json()["id"]
    done = wait_until(client, run_id, {"done", "failed"})
    steps = print_trace(client, run_id)
    assert done["status"] == "done" and "delete_everything" in done["final_answer"]
    failed = json.loads(steps[1]["result"])
    assert (
        failed["error_code"] == "unknown_tool" and "search_code" in failed["details"]["available"]
    )


def scenario_bad_arguments(client: TestClient, project_id: int) -> None:
    print("\n[场景 3] 异常可控：错误的参数被拒绝，模型修正后继续")
    run_id = client.post(
        f"/api/projects/{project_id}/agent/runs", json={"task": "[badargs] 读取文件"}
    ).json()["id"]
    done = wait_until(client, run_id, {"done", "failed"})
    steps = print_trace(client, run_id)
    assert done["status"] == "done", done
    assert json.loads(steps[1]["result"])["error_code"] == "invalid_tool_arguments"
    assert json.loads(steps[3]["result"])["start_line"] == 170


def scenario_pytest_denied(client: TestClient, project_id: int) -> None:
    print("\n[场景 4] 安全：项目未受信任时 run_pytest 被拒绝，模型改为阅读代码")
    run_id = client.post(
        f"/api/projects/{project_id}/agent/runs", json={"task": "[pytest] 运行测试"}
    ).json()["id"]
    done = wait_until(client, run_id, {"done", "failed"})
    steps = print_trace(client, run_id)
    assert done["status"] == "done"
    assert json.loads(steps[1]["result"])["error_code"] == "tool_permission_denied"


def scenario_pytest_allowed(client: TestClient, project_id: int) -> None:
    print("\n[场景 5] 安全：用户开启信任开关后，Agent 在真实仓库中运行 pytest")
    # 开关只能由用户通过接口开启，模型无法做到
    trusted = client.post(f"/api/projects/{project_id}/trust", json={"trust_code_execution": True})
    assert trusted.status_code == 200 and trusted.json()["trust_code_execution"] is True
    run_id = client.post(
        f"/api/projects/{project_id}/agent/runs", json={"task": "[pytest-real] 运行测试"}
    ).json()["id"]
    done = wait_until(client, run_id, {"done", "failed"}, timeout=60)
    steps = print_trace(client, run_id)
    assert done["status"] == "done", done
    result = json.loads(steps[1]["result"])
    assert result["returncode"] == 0 and result["timed_out"] is False
    assert "passed" in result["stdout"] and "17 passed" in done["final_answer"]
    assert result["command"].startswith(
        "python -m pytest -p no:cacheprovider tests/unit/test_config.py"
    )
    client.post(f"/api/projects/{project_id}/trust", json={"trust_code_execution": False})


def scenario_cancel(client: TestClient, project_id: int) -> None:
    print("\n[场景 6] 取消：模型响应期间用户取消任务")
    run_id = client.post(
        f"/api/projects/{project_id}/agent/runs", json={"task": "[slow] 慢慢分析"}
    ).json()["id"]
    wait_until(client, run_id, {"planning", "reasoning"})
    response = client.post(f"/api/agent/runs/{run_id}/cancel")
    assert response.status_code == 200
    done = wait_until(client, run_id, {"cancelled"})
    steps = print_trace(client, run_id)
    assert done["status"] == "cancelled" and done["error"] is None
    # 取消在工具执行之前生效：模型已经回复的那一步被如实记录，但没有任何工具被执行
    assert all(step["tool_name"] is None for step in steps)


def main() -> int:
    server, model = start_fake_model()
    port = server.server_address[1]
    try:
        with (
            tempfile.TemporaryDirectory(prefix="rp_accept3_") as data_dir,
            make_client(Path(data_dir), port) as client,
        ):
            print(f"导入真实仓库: {PROJECT_ROOT}")
            imported = client.post("/api/projects", json={"root_path": str(PROJECT_ROOT)})
            assert imported.status_code == 201, imported.text
            project = imported.json()
            print(
                f"  项目 #{project['id']}：{project['file_count']} 个文件，"
                f"{project['chunk_count']} 个代码块"
            )
            scenario_analysis(client, project["id"], model)
            scenario_unknown_tool(client, project["id"])
            scenario_bad_arguments(client, project["id"])
            scenario_pytest_denied(client, project["id"])
            scenario_pytest_allowed(client, project["id"])
            scenario_cancel(client, project["id"])
    finally:
        server.shutdown()
    print("\n阶段 3 验收通过：6 个场景全部符合预期。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
