"""Agent 工具调用评测：用固定的任务集检查模型是否选对了工具、是否读到了正确的文件、引用是否真实。

评测不依赖模型的具体措辞，只看可以从执行轨迹中客观核对的事实：

- **工具选择**：每个任务列出若干“要求”，每个要求给出一组可接受的工具（用到其中任何一个即满足）。
  例如“定位 login 的实现”可以由 ``search_code``、``get_symbol`` 或 ``search_references`` 之一完成，
  但“读取实现细节”必须用 ``read_file``。
- **文件命中**：期望的文件必须出现在某个工具调用的参数里，或出现在最终回答中。
- **引用真实**：最终回答里 ``[路径:起-止]`` 形式的引用，路径必须是项目里已索引的文件。
- **任务完成**：状态为 ``done``，且步数不超过预算。

真实模型的输出有随机性，评测脚本支持 ``--repeat`` 重复运行并报告通过率。这里的“通过”只说明
模型选对了工具并给出了有依据的回答，不代表回答内容正确——回答质量仍需要人工抽查。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any

TERMINAL_STATUSES = {"done", "failed", "timeout", "cancelled", "max_steps"}
CITATION = re.compile(r"\[([^\[\]\s]+?):(\d+)-(\d+)\]")
DEFAULT_STEP_BUDGET = 12


@dataclass(frozen=True)
class AgentCase:
    """一个评测任务。``requirements`` 的每一项是一组可接受的工具（任选其一）。"""

    task: str
    requirements: list[list[str]]
    files: list[str] = field(default_factory=list)
    max_steps: int = DEFAULT_STEP_BUDGET
    # 需要项目开启信任开关（会运行 pytest）
    needs_trust: bool = False


AGENT_CASES: list[AgentCase] = [
    AgentCase(
        task="login 在哪里实现？校验密码时用的是什么比较方式",
        requirements=[["search_code", "get_symbol", "search_references"], ["read_file"]],
        files=["shop/auth.py"],
    ),
    AgentCase(
        task="取消订单的逻辑在哪里，订单有哪些状态",
        requirements=[["search_code", "get_symbol", "search_references"], ["read_file"]],
        files=["shop/orders.py"],
    ),
    AgentCase(
        task="refund 方法被哪些地方调用",
        requirements=[["search_references", "search_code"]],
        files=["shop/payments.py"],
    ),
    AgentCase(
        task="上传文件时允许哪些扩展名，在哪里校验",
        requirements=[["search_code", "search_references"], ["read_file"]],
        files=["shop/uploads.py"],
    ),
    AgentCase(
        task="项目有哪些模块，目录结构是怎样的",
        requirements=[["get_project_structure", "list_files"]],
    ),
    AgentCase(
        task="运行项目的测试并告诉我结果",
        requirements=[["run_pytest"]],
        needs_trust=True,
    ),
]


@dataclass
class CaseResult:
    task: str
    status: str
    steps: int
    tools_used: list[str]
    requirements_met: list[bool]
    files_hit: dict[str, bool]
    citations_valid: bool
    passed: bool
    final_answer: str = ""


def _paths_in(value: Any) -> str:
    """把工具参数里所有字符串值拼起来，用于判断是否引用了某个文件。"""
    try:
        return json.dumps(value, ensure_ascii=False)
    except TypeError:
        return str(value)


def score_case(
    case: AgentCase, run: dict, steps: list[dict], indexed_files: set[str]
) -> CaseResult:
    tools_used = [s["tool_name"] for s in steps if s.get("tool_name")]
    arguments_text = " ".join(_paths_in(s.get("arguments")) for s in steps)
    final_answer = run.get("final_answer") or ""
    requirements_met = [
        any(tool in tools_used for tool in alternatives) for alternatives in case.requirements
    ]
    files_hit = {path: path in arguments_text or path in final_answer for path in case.files}
    citations_valid = True
    for path, start, end in CITATION.findall(final_answer):
        if path not in indexed_files or int(start) > int(end) or int(start) < 1:
            citations_valid = False
    passed = (
        run.get("status") == "done"
        and all(requirements_met)
        and all(files_hit.values())
        and citations_valid
        and run.get("step_count", 0) <= case.max_steps
    )
    return CaseResult(
        task=case.task,
        status=run.get("status", ""),
        steps=run.get("step_count", len(steps)),
        tools_used=tools_used,
        requirements_met=requirements_met,
        files_hit=files_hit,
        citations_valid=citations_valid,
        passed=passed,
        final_answer=final_answer,
    )


def run_case(
    client: Any, project_id: int, case: AgentCase, *, timeout: float = 180.0
) -> tuple[dict, list[dict]]:
    """提交任务并等待其结束（真实模型可能需要几十秒）。"""
    response = client.post(f"/api/projects/{project_id}/agent/runs", json={"task": case.task})
    if response.status_code != 202:
        raise RuntimeError(f"提交任务失败: {response.status_code} {response.text}")
    run_id = response.json()["id"]
    deadline = time.monotonic() + timeout
    run = response.json()
    while run["status"] not in TERMINAL_STATUSES:
        if time.monotonic() > deadline:
            client.post(f"/api/agent/runs/{run_id}/cancel")
            break
        time.sleep(0.5)
        run = client.get(f"/api/agent/runs/{run_id}").json()
    steps: list[dict] = []
    after = 0
    while True:
        page = client.get(f"/api/agent/runs/{run_id}/steps", params={"after": after}).json()
        steps.extend(page["steps"])
        if page["next_after"] <= after:
            break
        after = page["next_after"]
    return run, steps


def summarize(results: list[CaseResult]) -> dict[str, float]:
    total = len(results) or 1
    return {
        "pass_rate": sum(r.passed for r in results) / total,
        "tool_selection_rate": (sum(all(r.requirements_met) for r in results) / total),
        "file_hit_rate": sum(all(r.files_hit.values()) for r in results) / total,
        "citation_valid_rate": sum(r.citations_valid for r in results) / total,
        "completion_rate": sum(r.status == "done" for r in results) / total,
    }


def results_to_dict(results: list[CaseResult]) -> list[dict]:
    return [asdict(r) for r in results]
