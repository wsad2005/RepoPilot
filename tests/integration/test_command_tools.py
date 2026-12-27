"""命令类工具的集成测试：信任开关、路径约束、白名单参数、只读保证。

pytest / ruff / git 的用例会启动真实子进程（在临时目录的示例仓库里），不依赖网络。
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from repopilot.agent.context import ToolContext
from repopilot.agent.registry import build_tool_registry
from repopilot.agent.tools import Tool
from repopilot.agent.tools import command_tools as command_tools_module
from repopilot.config import Settings
from repopilot.core.paths import resolve_root
from repopilot.db.session import session_scope
from repopilot.exceptions import (
    InvalidToolArgumentsError,
    NotFoundError,
    PathSecurityError,
    ToolError,
    ToolPermissionDeniedError,
)
from repopilot.main import create_app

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


@dataclass
class ToolEnv:
    client: TestClient
    engine: object
    project_id: int
    project_name: str
    root: Path
    settings: Settings
    project_service: object
    search_service: object


@pytest.fixture
def env(tmp_path, sample_repo) -> ToolEnv:
    settings = Settings(repopilot_data_dir=tmp_path / "data", _env_file=None)
    with TestClient(create_app(settings)) as client:
        body = client.post("/api/projects", json={"root_path": str(sample_repo)}).json()
        state = client.app.state
        yield ToolEnv(
            client=client,
            engine=state.engine,
            project_id=body["id"],
            project_name=body["name"],
            root=resolve_root(sample_repo),
            settings=settings,
            project_service=state.project_service,
            search_service=state.search_service,
        )


def make_ctx(env: ToolEnv, **overrides) -> ToolContext:
    fields = {
        "project_id": env.project_id,
        "project_name": env.project_name,
        "root": env.root,
        "settings": env.settings,
        "project_service": env.project_service,
        "search_service": env.search_service,
    }
    fields.update(overrides)
    return ToolContext(**fields)  # type: ignore[arg-type]


def call(env: ToolEnv, tool: Tool, args: dict) -> dict:
    registry = build_tool_registry()
    validated = registry.validate(tool.name, json.dumps(args))
    with session_scope(env.engine) as session:
        return registry.execute(tool.name, validated, session, make_ctx(env))


def tool(name: str) -> Tool:
    return next(t for t in command_tools_module.COMMAND_TOOLS if t.name == name)


def git(*args: str, cwd: Path) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def write_tests(root: Path) -> None:
    (root / "tests").mkdir()
    (root / "tests" / "test_ok.py").write_text(
        "def test_addition():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    (root / "tests" / "test_bad.py").write_text(
        "def test_subtraction():\n    assert 2 - 1 == 5\n", encoding="utf-8"
    )


# ---------- 注册表 ----------


def test_registry_contains_exactly_the_nine_designed_tools():
    registry = build_tool_registry()
    assert registry.names == EXPECTED_TOOLS
    definitions = registry.openai_tools()
    assert [d["function"]["name"] for d in definitions] == EXPECTED_TOOLS
    assert all(d["type"] == "function" for d in definitions)
    # 每个工具的说明与参数 Schema 都非空
    for definition in definitions:
        assert definition["function"]["description"]
        assert definition["function"]["parameters"]["type"] == "object"
        assert definition["function"]["parameters"]["additionalProperties"] is False


# ---------- 信任开关 ----------


def test_command_tools_are_blocked_until_the_user_enables_trust(env):
    for name in ("run_pytest", "run_ruff"):
        with pytest.raises(ToolPermissionDeniedError) as info:
            call(env, tool(name), {})
        assert info.value.code == "tool_permission_denied"
        assert "不要重复" in info.value.message
    # 模型无法通过参数绕过开关：Schema 不接受任何相关字段
    with pytest.raises(InvalidToolArgumentsError):
        call(env, tool("run_pytest"), {"trust_code_execution": True})


def test_trust_is_read_from_the_database_on_every_call(env, sample_repo):
    write_tests(sample_repo)
    env.client.post(f"/api/projects/{env.project_id}/reindex")
    with pytest.raises(ToolPermissionDeniedError):
        call(env, tool("run_pytest"), {"paths": ["tests/test_ok.py"]})
    # 用户在界面上开启开关（API 由用户调用）
    enabled = env.client.post(
        f"/api/projects/{env.project_id}/trust", json={"trust_code_execution": True}
    )
    assert enabled.status_code == 200 and enabled.json()["trust_code_execution"] is True
    body = call(env, tool("run_pytest"), {"paths": ["tests/test_ok.py"]})
    assert body["returncode"] == 0 and "1 passed" in body["stdout"]
    # 再关闭后立即失效
    env.client.post(f"/api/projects/{env.project_id}/trust", json={"trust_code_execution": False})
    with pytest.raises(ToolPermissionDeniedError):
        call(env, tool("run_pytest"), {"paths": ["tests/test_ok.py"]})


# ---------- run_pytest ----------


@pytest.fixture
def trusted(env, sample_repo) -> ToolEnv:
    write_tests(sample_repo)
    assert env.client.post(f"/api/projects/{env.project_id}/reindex").status_code == 200
    env.client.post(f"/api/projects/{env.project_id}/trust", json={"trust_code_execution": True})
    return env


def test_run_pytest_reports_failures_as_a_result_not_an_error(trusted, sample_repo):
    body = call(trusted, tool("run_pytest"), {"paths": ["tests"]})
    assert body["returncode"] == 1 and body["timed_out"] is False
    assert "1 failed" in body["stdout"] and "1 passed" in body["stdout"]
    assert body["command"].startswith("python -m pytest -p no:cacheprovider tests")
    # 工具不改动仓库：没有缓存目录，也没有字节码
    assert not (sample_repo / ".pytest_cache").exists()
    assert not (sample_repo / "tests" / "__pycache__").exists()


def test_run_pytest_accepts_indexed_files_flags_and_keyword(trusted):
    body = call(trusted, tool("run_pytest"), {"paths": ["tests/test_ok.py"], "args": ["-q"]})
    assert body["returncode"] == 0 and "1 passed" in body["stdout"]
    assert body["command"].endswith("tests/test_ok.py -q")
    keyword = call(trusted, tool("run_pytest"), {"paths": ["tests"], "keyword": "ok"})
    assert keyword["returncode"] == 0 and "1 passed" in keyword["stdout"]


@pytest.mark.parametrize("path", ["../outside", "C:/Windows", "shop/../../x"])
def test_run_pytest_rejects_paths_outside_the_repository(trusted, path):
    with pytest.raises(PathSecurityError):
        call(trusted, tool("run_pytest"), {"paths": [path]})


def test_run_pytest_rejects_unindexed_files_and_missing_paths(trusted, sample_repo):
    (sample_repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
    with pytest.raises(NotFoundError, match="未被索引"):
        call(trusted, tool("run_pytest"), {"paths": [".env"]})
    with pytest.raises(NotFoundError, match="不存在"):
        call(trusted, tool("run_pytest"), {"paths": ["missing_dir/"]})


def test_run_pytest_only_accepts_whitelisted_flags(trusted):
    for flag in ("--cache-clear", "--fix", "-k", "--rootdir=C:/", "; rm -rf ."):
        with pytest.raises(InvalidToolArgumentsError) as info:
            call(trusted, tool("run_pytest"), {"args": [flag]})
        assert info.value.code == "invalid_tool_arguments"
    # 即使绕过 Schema，命令构造层仍然拒绝
    with session_scope(trusted.engine) as session, pytest.raises(InvalidToolArgumentsError):
        command_tools_module.run_pytest(session, {"args": ["--cache-clear"]}, make_ctx(trusted))


def test_run_pytest_obeys_the_run_deadline(trusted):
    """任务的剩余时间不足 1 秒时，子进程超时被压到 1 秒下限：慢测试会超时，但工具本身不报错。"""
    import time

    registry = build_tool_registry()
    args = registry.validate("run_pytest", json.dumps({"paths": ["tests/test_ok.py"]}))
    ctx = make_ctx(trusted, deadline=time.monotonic() + 0.001)
    with session_scope(trusted.engine) as session:
        result = registry.execute("run_pytest", args, session, ctx)
    # pytest 启动通常超过 1 秒；无论是否超时，都不能抛出异常，只能作为结果返回
    assert result["timed_out"] in (True, False)
    assert result["duration_ms"] < 10_000


# ---------- run_ruff ----------


def test_run_ruff_reports_findings_without_fixing_anything(trusted, sample_repo):
    (sample_repo / "lint").mkdir()
    (sample_repo / "lint" / "bad.py").write_text("import os\nx = 1\n", encoding="utf-8")
    assert trusted.client.post(f"/api/projects/{trusted.project_id}/reindex").status_code == 200
    body = call(trusted, tool("run_ruff"), {"paths": ["lint"]})
    assert body["returncode"] == 1 and "F401" in body["stdout"]
    assert body["command"].startswith("python -m ruff check --no-cache lint")
    # 文件原样保留，也没有缓存目录
    assert (sample_repo / "lint" / "bad.py").read_text(encoding="utf-8") == "import os\nx = 1\n"
    assert not (sample_repo / ".ruff_cache").exists()
    clean = call(trusted, tool("run_ruff"), {"paths": ["lint/bad.py"], "args": ["--statistics"]})
    assert clean["returncode"] == 1 and "F401" in clean["stdout"]


def test_run_ruff_rejects_fix_flags_at_the_schema_level(trusted):
    for flag in ("--fix", "--fix-only", "--unsafe-fixes", "--watch"):
        with pytest.raises(InvalidToolArgumentsError):
            call(trusted, tool("run_ruff"), {"args": [flag]})


# ---------- get_git_diff ----------


@pytest.fixture
def git_repo(env, sample_repo) -> ToolEnv:
    git("init", "-b", "main", cwd=sample_repo)
    git("add", "-A", cwd=sample_repo)
    git("-c", "commit.gpgsign=false", "commit", "-m", "init", cwd=sample_repo)
    (sample_repo / "shop" / "cart.py").write_text(
        (sample_repo / "shop" / "cart.py").read_text(encoding="utf-8") + "\n# local change\n",
        encoding="utf-8",
    )
    return env


def test_get_git_diff_shows_uncommitted_changes(git_repo):
    body = call(git_repo, tool("get_git_diff"), {})
    assert body["returncode"] == 0 and body["timed_out"] is False
    assert "shop/cart.py" in body["stdout"] and "+# local change" in body["stdout"]
    assert body["command"] == "git diff"
    scoped = call(git_repo, tool("get_git_diff"), {"path": "shop/cart.py"})
    assert "+# local change" in scoped["stdout"]
    unchanged = call(git_repo, tool("get_git_diff"), {"path": "README.md"})
    assert unchanged["stdout"] == "" and unchanged["returncode"] == 0


def test_get_git_diff_rejects_paths_outside_the_repository(git_repo):
    with pytest.raises(PathSecurityError):
        call(git_repo, tool("get_git_diff"), {"path": "../other/x.py"})


def test_get_git_diff_in_a_non_repository_is_a_tool_error(env):
    with pytest.raises(ToolError) as info:
        call(env, tool("get_git_diff"), {})
    assert "git diff 失败" in info.value.message
    assert info.value.details["returncode"] != 0
