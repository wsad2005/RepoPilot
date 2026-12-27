"""Agent 工具调用评测的机制测试：用假模型按剧本走一遍，验证评分规则本身是对的。

这里不评价任何真实模型的工具选择能力，只确认“选对工具且引用真实 → 通过；选错工具、漏读文件、
引用不存在的文件 → 不通过”这些判定按定义工作。
"""

from __future__ import annotations

import pytest

from repopilot.evaluation.agent_eval import AGENT_CASES, run_case, score_case, summarize
from repopilot.evaluation.sample_repo import write_sample_repo
from support import ScriptedLLM, make_test_client, reply, tool_call, tool_reply

LOGIN_CASE = AGENT_CASES[0]


@pytest.fixture
def client_and_project(tmp_path):
    llm = ScriptedLLM([])
    with make_test_client(tmp_path, llm) as client:
        repo = write_sample_repo(tmp_path / "sample", with_tests=True)
        response = client.post(
            "/api/projects", json={"root_path": str(repo), "trust_code_execution": True}
        )
        assert response.status_code == 201, response.text
        project_id = response.json()["id"]
        indexed = {f["rel_path"] for f in client.get(f"/api/projects/{project_id}/files").json()}
        yield client, llm, project_id, indexed


def test_correct_tool_sequence_with_real_citations_passes(client_and_project):
    client, llm, project_id, indexed = client_and_project
    llm.replies.extend(
        [
            tool_reply(tool_call("search_code", {"query": "login"})),
            tool_reply(tool_call("read_file", {"path": "shop/auth.py", "start_line": 16})),
            reply("login 在 [shop/auth.py:16-23]，用 hmac.compare_digest 比较。"),
        ]
    )
    run, steps = run_case(client, project_id, LOGIN_CASE, timeout=20)
    result = score_case(LOGIN_CASE, run, steps, indexed)
    # 每次模型调用记一步、每次工具调用记一步：3 次模型调用 + 2 次工具调用
    assert run["status"] == "done" and len(steps) == run["step_count"] == 5
    assert result.tools_used == ["search_code", "read_file"]
    assert result.requirements_met == [True, True]
    assert result.files_hit == {"shop/auth.py": True}
    assert result.citations_valid is True
    assert result.passed is True


def test_wrong_tools_and_missing_file_fail(client_and_project):
    client, llm, project_id, indexed = client_and_project
    llm.replies.extend(
        [
            tool_reply(tool_call("list_files", {})),
            reply("没有找到相关代码。"),
        ]
    )
    run, steps = run_case(client, project_id, LOGIN_CASE, timeout=20)
    result = score_case(LOGIN_CASE, run, steps, indexed)
    assert result.status == "done"
    assert result.requirements_met == [False, False]
    assert result.files_hit == {"shop/auth.py": False}
    assert result.passed is False


def test_citation_to_unindexed_file_fails(client_and_project):
    client, llm, project_id, indexed = client_and_project
    llm.replies.extend(
        [
            tool_reply(tool_call("search_code", {"query": "login"})),
            tool_reply(tool_call("read_file", {"path": "shop/auth.py"})),
            reply("login 在 [shop/auth.py:16-23]；另见 [shop/imagined.py:1-2]。"),
        ]
    )
    run, steps = run_case(client, project_id, LOGIN_CASE, timeout=20)
    result = score_case(LOGIN_CASE, run, steps, indexed)
    assert result.requirements_met == [True, True] and result.files_hit["shop/auth.py"]
    assert result.citations_valid is False and result.passed is False


def test_failed_run_never_passes_even_with_good_steps(client_and_project):
    client, llm, project_id, indexed = client_and_project
    llm.replies.extend(
        [
            tool_reply(tool_call("search_code", {"query": "login"})),
            tool_reply(tool_call("read_file", {"path": "shop/auth.py"})),
        ]
    )  # 预设回答用完 → 模型调用抛错 → 任务失败
    run, steps = run_case(client, project_id, LOGIN_CASE, timeout=20)
    assert run["status"] == "failed"
    result = score_case(LOGIN_CASE, run, steps, indexed)
    assert result.requirements_met == [True, True] and result.passed is False


def test_run_pytest_case_passes_when_tests_actually_run(client_and_project):
    client, llm, project_id, indexed = client_and_project
    case = next(c for c in AGENT_CASES if c.needs_trust)
    llm.replies.extend(
        [tool_reply(tool_call("run_pytest", {"paths": ["tests"]})), reply("测试通过")]
    )
    run, steps = run_case(client, project_id, case, timeout=30)
    result = score_case(case, run, steps, indexed)
    assert result.tools_used == ["run_pytest"]
    assert '"returncode": 0' in steps[-2]["result"]
    assert result.passed is True


def test_summary_averages_each_metric():
    good = score_case(
        LOGIN_CASE,
        {"status": "done", "step_count": 3, "final_answer": "[shop/auth.py:1-2]"},
        [
            {"tool_name": "search_code", "arguments": {"query": "login", "path": "shop/auth.py"}},
            {"tool_name": "read_file"},
        ],
        {"shop/auth.py"},
    )
    bad = score_case(
        LOGIN_CASE, {"status": "failed", "step_count": 0, "final_answer": None}, [], set()
    )
    summary = summarize([good, bad])
    assert summary == {
        "pass_rate": 0.5,
        "tool_selection_rate": 0.5,
        "file_hit_rate": 0.5,
        "citation_valid_rate": 1.0,
        "completion_rate": 0.5,
    }
