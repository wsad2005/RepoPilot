"""生成演示仓库：把示例商城后端写到一个目录，供导入 RepoPilot 做演示或手工验收。

运行：``.venv\\Scripts\\python.exe scripts\\make_demo_repo.py [目标目录] [--force]``

- 不指定目录时写到当前目录下的 ``demo-repo``。
- 目标目录已存在且非空时拒绝写入，加 ``--force`` 才覆盖同名文件（不会删除其他文件）。
- 仓库附带一个 pytest 用例（``tests/test_utils.py``），导入时开启“允许运行 pytest / ruff”后，
  Agent 的 ``run_pytest`` 工具就有东西可跑。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from repopilot.evaluation.sample_repo import write_sample_repo


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 RepoPilot 演示仓库")
    parser.add_argument("target", nargs="?", default="demo-repo", help="目标目录（默认 demo-repo）")
    parser.add_argument("--force", action="store_true", help="目标目录非空时仍然写入")
    args = parser.parse_args(argv)
    target = Path(args.target).resolve()
    if target.exists() and any(target.iterdir()) and not args.force:
        print(f"目录已存在且非空：{target}。加 --force 覆盖同名文件。")
        return 1
    write_sample_repo(target, with_tests=True)
    print(f"演示仓库已生成：{target}")
    print("启动 RepoPilot 后在“导入仓库”中填写该目录，并按需勾选“允许运行 pytest / ruff”。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
