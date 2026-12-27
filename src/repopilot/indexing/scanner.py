"""仓库扫描器：遍历目录，过滤掉不该索引的内容，读取文本并计算哈希。

扫描只做“找到并读取”，不理解代码结构；解析由 parser 负责。
"""

from __future__ import annotations

import hashlib
import os
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from repopilot.core.paths import to_relpath
from repopilot.exceptions import TooManyFilesError
from repopilot.indexing import ignore
from repopilot.logging_config import get_logger

_logger = get_logger(__name__)

# 依次尝试的编码。gb18030 兼容 GBK/GB2312，中文 Windows 环境下的旧文件常用
_ENCODINGS = ("utf-8-sig", "gb18030")
_BINARY_SNIFF_BYTES = 8192
_SAMPLE_LIMIT = 5


@dataclass(frozen=True)
class ScannedFile:
    """一个通过过滤、已读入内存的文本文件。"""

    rel_path: str
    abs_path: Path
    suffix: str
    size_bytes: int
    content_hash: str
    text: str


@dataclass
class ScanResult:
    files: list[ScannedFile] = field(default_factory=list)
    # 跳过原因 -> 数量，例如 {"ignored_dir": 3, "sensitive": 1}
    skipped: Counter[str] = field(default_factory=Counter)
    # 每种原因最多保留的样例路径，便于向用户解释“为什么这个文件没被索引”
    skipped_samples: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))

    def skip(self, reason: str, rel_path: str) -> None:
        self.skipped[reason] += 1
        samples = self.skipped_samples[reason]
        if len(samples) < _SAMPLE_LIMIT:
            samples.append(rel_path)


def _decode(raw: bytes) -> str | None:
    for encoding in _ENCODINGS:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


class Scanner:
    def __init__(
        self,
        *,
        max_file_bytes: int = 1_048_576,
        max_files: int = 20_000,
        exclude_paths: Iterable[Path] = (),
    ) -> None:
        self.max_file_bytes = max_file_bytes
        self.max_files = max_files
        # 需要整体跳过的绝对路径（例如 RepoPilot 自己的数据目录恰好位于被导入的仓库内）
        self._excluded = {_norm_key(p) for p in exclude_paths}

    def scan(self, root: Path) -> ScanResult:
        """遍历仓库根目录。目录级符号链接与 junction 不跟随，文件级符号链接直接跳过。"""
        result = ScanResult()
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=_raise):
            self._prune_dirs(Path(dirpath), dirnames, root, result)
            for filename in sorted(filenames):
                path = Path(dirpath) / filename
                rel = to_relpath(path, root)
                self._handle_file(path, rel, result)
                if len(result.files) > self.max_files:
                    raise TooManyFilesError(
                        f"文件数量超过上限 {self.max_files}，已停止扫描",
                        details={"max_files": self.max_files},
                    )
        return result

    def _prune_dirs(
        self, parent: Path, dirnames: list[str], root: Path, result: ScanResult
    ) -> None:
        for name in list(dirnames):
            path = parent / name
            if _is_link(path):
                reason = "linked_dir"
            elif ignore.is_ignored_dir(name):
                reason = "ignored_dir"
            elif _norm_key(path) in self._excluded:
                reason = "excluded_dir"
            else:
                continue
            result.skip(reason, to_relpath(path, root))
            dirnames.remove(name)

    def _handle_file(self, path: Path, rel: str, result: ScanResult) -> None:
        name = path.name
        if _is_link(path):
            result.skip("linked_file", rel)
            return
        if ignore.is_sensitive_file(name):
            result.skip("sensitive", rel)
            return
        if not ignore.is_supported_file(name):
            result.skip("unsupported", rel)
            return
        try:
            size = path.stat().st_size
        except OSError as exc:
            _logger.warning("无法访问文件 %s: %s", rel, exc)
            result.skip("unreadable", rel)
            return
        if size > self.max_file_bytes:
            result.skip("too_large", rel)
            return
        try:
            raw = path.read_bytes()
        except OSError as exc:
            _logger.warning("读取文件失败 %s: %s", rel, exc)
            result.skip("unreadable", rel)
            return
        if b"\x00" in raw[:_BINARY_SNIFF_BYTES]:
            result.skip("binary", rel)
            return
        text = _decode(raw)
        if text is None:
            result.skip("undecodable", rel)
            return
        result.files.append(
            ScannedFile(
                rel_path=rel,
                abs_path=path,
                suffix=ignore.file_suffix(name),
                size_bytes=size,
                content_hash=hashlib.sha256(raw).hexdigest(),
                text=text,
            )
        )


def _is_link(path: Path) -> bool:
    # os.walk 默认不跟随符号链接，但 Windows 上的 junction 需要显式判断
    return os.path.islink(path) or os.path.isjunction(path)


def _norm_key(path: Path) -> str:
    return os.path.normcase(str(Path(path).resolve()))


def _raise(error: OSError) -> None:
    # os.walk 默认吞掉目录访问错误；这里改为向上抛出，避免静默漏掉整个子目录
    raise error
