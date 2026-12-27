"""扫描器测试：该跳过的不进索引，该读的读得正确。"""

import os
import sys

import pytest

from repopilot.core.paths import resolve_root
from repopilot.exceptions import TooManyFilesError
from repopilot.indexing.ignore import is_sensitive_file, is_supported_file
from repopilot.indexing.scanner import Scanner


def write(root, rel, content="x = 1\n", encoding="utf-8"):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode(encoding) if isinstance(content, str) else content)
    return path


@pytest.fixture
def tree(tmp_path):
    write(tmp_path, "app/main.py")
    write(tmp_path, "app/core/util.py", "import os\n")
    write(tmp_path, "README.md")
    write(tmp_path, "Makefile")
    # 应被跳过：忽略目录
    write(tmp_path, ".git/HEAD")
    write(tmp_path, ".venv/Lib/site-packages/pkg/__init__.py")
    write(tmp_path, "node_modules/a/index.js")
    write(tmp_path, "app/__pycache__/main.cpython-314.pyc")
    # 应被跳过：敏感文件
    write(tmp_path, ".env")
    write(tmp_path, "app/.env.local")
    write(tmp_path, "certs/server.pem")
    write(tmp_path, "id_rsa")
    write(tmp_path, "config/credentials.json")
    # 应被跳过：不支持的后缀、二进制内容
    write(tmp_path, "logo.png")
    write(tmp_path, "app/data.bin")
    write(tmp_path, "app/hidden_null.py", b"a = 1\x00print(a)")
    return resolve_root(tmp_path)


def indexed_paths(root, **limits):
    result = Scanner(**limits).scan(root)
    return sorted(f.rel_path for f in result.files), result


def test_only_supported_non_sensitive_files_are_indexed(tree):
    paths, _ = indexed_paths(tree)
    assert paths == ["Makefile", "README.md", "app/core/util.py", "app/main.py"]


def test_skip_reasons_are_reported_with_samples(tree):
    _, result = indexed_paths(tree)
    assert result.skipped["sensitive"] == 5
    assert result.skipped["ignored_dir"] == 4
    assert result.skipped["unsupported"] == 2  # logo.png、app/data.bin
    assert result.skipped["binary"] == 1
    assert ".env" in result.skipped_samples["sensitive"]
    assert "app/__pycache__" in result.skipped_samples["ignored_dir"]


def test_build_metadata_directories_are_ignored(tmp_path):
    # pip 可编辑安装会在源码目录里生成 <包名>.egg-info，它是构建产物，不是项目代码
    write(tmp_path, "demo.egg-info/PKG-INFO", "Metadata-Version: 2.1\n")
    write(tmp_path, "pkg/demo.dist-info/METADATA", "Name: demo\n")
    write(tmp_path, "pkg/egg_info.py", "x = 1\n")  # 名字相似但不是目录，正常索引
    _, result = indexed_paths(tmp_path)
    assert [f.rel_path for f in result.files] == ["pkg/egg_info.py"]
    assert result.skipped["ignored_dir"] == 2


def test_file_metadata_hash_and_encoding(tmp_path):
    write(tmp_path, "utf8.py", "s = '中文'\n", encoding="utf-8")
    write(tmp_path, "gbk.py", "s = '中文'\n", encoding="gbk")
    write(tmp_path, "bom.py", b"\xef\xbb\xbfx = 1\n")
    write(tmp_path, "bad.py", b"s = '\xff\xfe\xfa'")
    root = resolve_root(tmp_path)
    result = Scanner().scan(root)
    by_path = {f.rel_path: f for f in result.files}

    assert set(by_path) == {"utf8.py", "gbk.py", "bom.py"}
    assert by_path["gbk.py"].text == "s = '中文'\n"  # 中文 Windows 常见的 GBK 文件可读
    assert by_path["bom.py"].text == "x = 1\n"  # BOM 被去掉，不污染第一行
    assert by_path["utf8.py"].suffix == ".py"
    assert len(by_path["utf8.py"].content_hash) == 64
    assert by_path["utf8.py"].content_hash != by_path["gbk.py"].content_hash
    assert result.skipped["undecodable"] == 1


def test_size_limit(tmp_path):
    write(tmp_path, "small.py", "a = 1\n")
    write(tmp_path, "large.py", "a = 1\n" * 100)
    paths, result = indexed_paths(resolve_root(tmp_path), max_file_bytes=10)
    assert paths == ["small.py"]
    assert result.skipped["too_large"] == 1


def test_file_count_limit_stops_scan(tmp_path):
    for i in range(5):
        write(tmp_path, f"m{i}.py")
    with pytest.raises(TooManyFilesError) as exc_info:
        indexed_paths(resolve_root(tmp_path), max_files=3)
    assert exc_info.value.details == {"max_files": 3}


def test_excluded_directory_is_skipped(tmp_path):
    write(tmp_path, "keep.py")
    write(tmp_path, "data/repopilot.db", "sqlite bytes")
    paths, result = indexed_paths(resolve_root(tmp_path), exclude_paths=[tmp_path / "data"])
    assert paths == ["keep.py"]
    assert result.skipped["excluded_dir"] == 1


@pytest.mark.skipif(sys.platform != "win32", reason="junction 仅 Windows")
def test_junction_directories_are_not_followed(tmp_path):
    import _winapi

    outside = tmp_path.parent / f"rp_scanner_outside_{os.getpid()}"
    outside.mkdir(exist_ok=True)
    write(outside, "leaked.py")
    link = tmp_path / "linked"
    try:
        _winapi.CreateJunction(str(outside), str(link))
        paths, result = indexed_paths(resolve_root(tmp_path))
    finally:
        os.rmdir(link)
    assert paths == []
    assert result.skipped["linked_dir"] == 1


@pytest.mark.parametrize(
    ("name", "sensitive", "supported"),
    [
        (".env", True, False),
        ("prod.env.local", True, False),
        ("server.pem", True, False),
        ("my_secrets.yaml", True, True),  # 是敏感文件：sensitive 检查先于后缀检查
        ("KEY.PEM", True, False),
        ("prod.env", True, False),
        ("deploy.aws_secrets.json", True, True),
        ("environment.py", False, True),
        ("secrets_manager.py", False, True),  # 正常代码文件，不因包含 secrets 一词被排除
        ("notes.txt", False, True),
        ("photo.jpg", False, False),
        ("Dockerfile", False, True),
    ],
)
def test_ignore_rules(name, sensitive, supported):
    assert is_sensitive_file(name) is sensitive
    assert is_supported_file(name) is supported
