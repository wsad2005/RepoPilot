"""仓库扫描时的忽略规则。规则基于名称匹配，不读取文件内容做判断。"""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import PurePosixPath

# 版本控制、虚拟环境、依赖、构建产物与 IDE 目录：体积大且与业务代码无关
IGNORED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        ".conda",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        ".tox",
        ".nox",
        "site-packages",
        "dist",
        "build",
        "target",
        "out",
        "coverage",
        ".idea",
        ".vscode",
        ".workbuddy",
    }
)

# 按后缀匹配的构建产物目录：pip 可编辑安装生成 ``<包名>.egg-info``，wheel 构建生成 ``*.dist-info``
_IGNORED_DIR_SUFFIXES = (".egg-info", ".dist-info")

# 敏感文件：可能包含密钥或凭据，绝不进入索引与模型上下文
SENSITIVE_PATTERNS = (
    ".env",
    ".env.*",
    "*.env",
    "*.env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.keystore",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    "id_dsa*",
    "*credentials.*",
    "*secrets.*",
    ".npmrc",
    ".netrc",
    ".htpasswd",
)

# 支持的文本文件后缀（小写）。不在此列表内的一律视为不支持
ALLOWED_SUFFIXES = frozenset(
    {
        ".py",
        ".pyi",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".md",
        ".rst",
        ".txt",
        ".sql",
        ".sh",
        ".ps1",
        ".bat",
        ".dockerfile",
        ".lock",
    }
)

# 无后缀但属于文本配置的文件名（必须是小写，因为比较前文件名会被转成小写）
SPECIAL_FILENAMES = frozenset(
    {"makefile", "dockerfile", "license", ".gitignore", ".gitattributes", ".editorconfig"}
)


def is_ignored_dir(name: str) -> bool:
    lowered = name.lower()
    return lowered in IGNORED_DIRS or lowered.endswith(_IGNORED_DIR_SUFFIXES)


def is_sensitive_file(name: str) -> bool:
    lowered = name.lower()
    return any(fnmatchcase(lowered, p) for p in SENSITIVE_PATTERNS)


def is_supported_file(name: str) -> bool:
    lowered = name.lower()
    return PurePosixPath(lowered).suffix in ALLOWED_SUFFIXES or lowered in SPECIAL_FILENAMES


def file_suffix(name: str) -> str:
    """文件的显示后缀；无后缀的特殊文件返回其小写文件名。"""
    suffix = PurePosixPath(name.lower()).suffix
    return suffix or name.lower()
