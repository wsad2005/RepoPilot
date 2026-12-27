"""Agent 工具调用评测脚本：对真实（或本地兼容接口的）模型运行固定任务集，报告通过率与各维度指标。

用法（在项目根目录执行）::

    .venv\\Scripts\\python.exe scripts\\eval_agent_tools.py                   # 运行 6 个任务
    .venv\\Scripts\\python.exe scripts\\eval_agent_tools.py --repeat 3        # 每个任务跑 3 次
    .venv\\Scripts\\python.exe scripts\\eval_agent_tools.py --json out.json  # 保存逐题结果
    .venv\\Scripts\\python.exe scripts\\eval_agent_tools.py --check           # 未通过时非零退出

说明：
- 模型配置来自环境变量或 ``.env``（``LLM_API_KEY`` / ``LLM_BASE_URL`` / ``LLM_MODEL``）。
  未配置时直接退出，不会发起任何请求。运行会向该模型服务发送示例仓库的代码片段与任务描述
  （示例代码，非用户代码）。
- 示例仓库以“允许运行 pytest / ruff”导入：其中有一个测试用例，供“运行测试”任务使用。示例代码是
  本项目自带的固定内容，运行它不会触及用户仓库。
- 评测只检查工具选择、文件命中与引用真实性，不评价回答内容的正确性；通过率低说明模型选错工具或
  没有依据地作答，通过率高也不代表回答一定正确。
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from repopilot.config import Settings
from repopilot.evaluation.agent_eval import (
    AGENT_CASES,
    results_to_dict,
    run_case,
    score_case,
    summarize,
)
from repopilot.evaluation.sample_repo import write_sample_repo
from repopilot.main import create_app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="RepoPilot Agent 工具调用评测")
    parser.add_argument("--repeat", type=int, default=1, help="每个任务重复运行的次数")
    parser.add_argument("--timeout", type=float, default=180.0, help="单个任务的等待上限（秒）")
    parser.add_argument(
        "--case", type=int, action="append", help="只运行指定编号的任务（从 1 开始）"
    )
    parser.add_argument("--json", type=Path, help="把逐题结果写入 JSON 文件")
    parser.add_argument("--check", action="store_true", help="有任务未通过时以状态 1 退出")
    args = parser.parse_args(argv)

    settings = Settings(repopilot_data_dir=Path(tempfile.mkdtemp(prefix="rp_eval_agent_")))
    if not settings.llm_configured:
        print("未配置模型（LLM_API_KEY / LLM_BASE_URL / LLM_MODEL）：评测需要模型服务，已退出。")
        return 2
    cases = [
        case
        for index, case in enumerate(AGENT_CASES, start=1)
        if not args.case or index in args.case
    ]
    print(f"模型：{settings.llm_model}  任务数：{len(cases)}  重复：{args.repeat}")

    results = []
    with TestClient(create_app(settings)) as client:
        repo = write_sample_repo(
            Path(tempfile.mkdtemp(prefix="rp_eval_agent_repo_")), with_tests=True
        )
        response = client.post(
            "/api/projects", json={"root_path": str(repo), "trust_code_execution": True}
        )
        if response.status_code != 201:
            raise SystemExit(f"导入示例仓库失败: {response.status_code} {response.text}")
        project_id = response.json()["id"]
        indexed = {f["rel_path"] for f in client.get(f"/api/projects/{project_id}/files").json()}
        for repeat in range(1, args.repeat + 1):
            for index, case in enumerate(AGENT_CASES, start=1):
                if case not in cases:
                    continue
                run, steps = run_case(client, project_id, case, timeout=args.timeout)
                result = score_case(case, run, steps, indexed)
                results.append(result)
                mark = "通过" if result.passed else "未通过"
                print(f"[第 {repeat} 轮] #{index} {mark}")
                print(f"    步数={result.steps}  工具={result.tools_used}")
                if not result.passed:
                    print(f"    状态={result.status} 工具要求={result.requirements_met}")
                    print(f"    文件命中={result.files_hit} 引用真实={result.citations_valid}")
                    print(f"    回答：{result.final_answer[:300]!r}")

    summary = summarize(results)
    print("\n汇总（按任务次数平均）：")
    for key, value in summary.items():
        print(f"  {key}: {value:.0%}")
    if args.json:
        args.json.write_text(
            json.dumps(
                {"summary": summary, "results": results_to_dict(results)},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"逐题结果已写入 {args.json}")
    if args.check and not all(r.passed for r in results):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
