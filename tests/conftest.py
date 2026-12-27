"""pytest 公共夹具。

``sample_repo`` 是一个内容固定的小型示例仓库（定义在 ``repopilot.evaluation.sample_repo``），
检索、会话测试、检索质量评测与演示数据都基于它，因此那里的内容一旦改动，相关测试的预期也要同步调整。
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from repopilot.config import Settings
from repopilot.evaluation import sample_repo as sample_repo_module
from repopilot.main import create_app

# 示例仓库定义在包内，与评测脚本、演示数据生成共用同一份内容
SAMPLE_FILES = sample_repo_module.SAMPLE_FILES


@pytest.fixture(autouse=True)
def isolated_settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """清掉可能影响配置的环境变量，保证测试不受开发机环境影响。"""
    prefixes = (
        "REPOPILOT_",
        "LLM_",
        "EMBEDDING_",
        "RETRIEVAL_",
        "MAX_FILE",
        "TEXT_CHUNK",
        "AGENT_",
    )
    for key in list(os.environ):
        if key.upper().startswith(prefixes):
            monkeypatch.delenv(key)


@pytest.fixture
def sample_repo(tmp_path):
    """把示例仓库写到临时目录，返回仓库根路径。"""
    return sample_repo_module.write_sample_repo(tmp_path / "sample")


@pytest.fixture
def app_client(tmp_path):
    """一个使用临时数据目录的应用实例，未配置任何密钥。"""
    settings = Settings(repopilot_data_dir=tmp_path / "data", _env_file=None)
    with TestClient(create_app(settings)) as client:
        yield client


@pytest.fixture
def sample_project_id(app_client, sample_repo) -> int:
    response = app_client.post("/api/projects", json={"root_path": str(sample_repo)})
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture(scope="module")
def app_client_module(tmp_path_factory):
    """模块级的应用实例：评测等需要共用同一个已导入项目的场景使用。"""
    settings = Settings(repopilot_data_dir=tmp_path_factory.mktemp("data"), _env_file=None)
    with TestClient(create_app(settings)) as client:
        yield client


@pytest.fixture(scope="module")
def sample_project_id_module(app_client_module, tmp_path_factory) -> int:
    root = sample_repo_module.write_sample_repo(tmp_path_factory.mktemp("sample"))
    response = app_client_module.post("/api/projects", json={"root_path": str(root)})
    assert response.status_code == 201, response.text
    return response.json()["id"]
