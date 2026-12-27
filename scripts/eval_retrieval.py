"""检索质量评测脚本：在示例仓库上实测关键词 / 混合检索的 Hit@1、Hit@3、Hit@5。

用法（在项目根目录执行）::

    .venv\\Scripts\\python.exe scripts\\eval_retrieval.py                # 关键词检索
    .venv\\Scripts\\python.exe scripts\\eval_retrieval.py --mode hybrid  # 混合检索
    .venv\\Scripts\\python.exe scripts\\eval_retrieval.py --mode both    # 两者都跑
    .venv\\Scripts\\python.exe scripts\\eval_retrieval.py --check        # 低于阈值时非零退出

说明：
- 题集与阈值与 ``tests/evaluation/test_retrieval_quality.py`` 共用同一份定义；阈值是按关键词检索
  在示例仓库上的实测值留出余量设定的，混合检索的基线需要接入真实 Embedding 模型后自行记录。
- 默认不读取任何密钥，也不发起网络请求。配置了 Embedding（环境变量或 ``.env``）并选择
  hybrid / both 时，会把**示例仓库**的代码块文本发送到 ``EMBEDDING_BASE_URL`` 指向的服务；
  这些示例代码不包含用户代码。数据目录使用临时目录，不会写入用户数据。
- 示例仓库很小、题目围绕它设计，这里的数字不能直接外推到大型真实仓库，只用于发现退化。
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from repopilot.config import Settings
from repopilot.evaluation.questions import RETRIEVAL_QUESTIONS, TOP_K, hit_counts, hit_rank
from repopilot.evaluation.sample_repo import write_sample_repo
from repopilot.main import create_app

# 与 tests/evaluation/test_retrieval_quality.py 保持一致
MIN_HIT5_OFF, MIN_HIT3_OFF, MIN_HIT1_OFF = 2, 3, 6


def evaluate(client: TestClient, project_id: int, mode: str, top_k: int) -> list[int | None]:
    ranks: list[int | None] = []
    for query, path, name in RETRIEVAL_QUESTIONS:
        response = client.post(
            f"/api/projects/{project_id}/search",
            json={"query": query, "top_k": top_k, "mode": mode},
        )
        if response.status_code != 200:
            raise SystemExit(f"检索失败: {response.status_code} {response.text}")
        body = response.json()
        ranks.append(hit_rank(body["results"], path, name))
    return ranks


def report(mode: str, ranks: list[int | None]) -> bool:
    total = len(RETRIEVAL_QUESTIONS)
    hits = hit_counts(ranks)
    print(f"\n== {mode} ==")
    for (query, path, name), rank in zip(RETRIEVAL_QUESTIONS, ranks, strict=True):
        print(f"  {str(rank) if rank else '-':>2}  {query!r} -> {path}:{name or '-'}")
    print(
        f"Hit@1={hits[1]}/{total}  Hit@3={hits[3]}/{total}  Hit@5={hits[5]}/{total}"
        f"（top_k={TOP_K}）"
    )
    ok = hits[5] >= total - MIN_HIT5_OFF and hits[3] >= total - MIN_HIT3_OFF
    ok = ok and hits[1] >= total - MIN_HIT1_OFF
    print("阈值检查: " + ("通过" if ok else "未通过"))
    return ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="RepoPilot 检索质量评测")
    parser.add_argument("--mode", choices=["keyword", "hybrid", "both"], default="keyword")
    parser.add_argument("--check", action="store_true", help="低于阈值时以状态 1 退出")
    args = parser.parse_args(argv)

    data_dir = Path(tempfile.mkdtemp(prefix="rp_eval_retrieval_"))
    settings = Settings(repopilot_data_dir=data_dir)
    modes = ["keyword", "hybrid"] if args.mode == "both" else [args.mode]
    if "hybrid" in modes and not settings.embedding_configured:
        print(
            "未配置 Embedding（EMBEDDING_API_KEY / EMBEDDING_BASE_URL / EMBEDDING_MODEL）："
            "跳过混合检索。"
        )
        modes = [m for m in modes if m != "hybrid"]
        if not modes:
            return 2

    repo = write_sample_repo(data_dir / "sample")
    with TestClient(create_app(settings)) as client:
        response = client.post("/api/projects", json={"root_path": str(repo)})
        if response.status_code != 201:
            raise SystemExit(f"导入示例仓库失败: {response.status_code} {response.text}")
        project = response.json()
        project_id = project["id"]
        print(f"示例仓库已导入：{project['file_count']} 个文件，{project['chunk_count']} 个代码块")
        print(f"检索模式（配置）：{client.get('/api/config').json()['retrieval_mode']}")
        results = {mode: report(mode, evaluate(client, project_id, mode, TOP_K)) for mode in modes}

    if args.check and not all(results.values()):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
