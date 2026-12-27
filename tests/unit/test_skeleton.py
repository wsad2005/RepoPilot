"""骨架安装检查：确认包已可导入，且依赖版本满足设计要求。"""

import importlib.metadata as md

import repopilot


def test_package_importable_with_version():
    assert repopilot.__version__ == md.version("repopilot")


def test_core_dependencies_installed():
    for name in ("fastapi", "sqlalchemy", "httpx", "jsonschema", "chromadb", "pytest", "respx"):
        assert md.version(name), f"{name} 未安装"
