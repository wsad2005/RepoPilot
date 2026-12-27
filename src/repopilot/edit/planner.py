"""修改计划：把“对哪些文件做哪些修改”转换成可审阅、可应用的计划。

一份计划中的每个文件都记录：
- 生成时文件内容的哈希 ``old_hash``（应用前比对，文件此后有变化则拒绝覆盖）；
- 将要写入的内容 ``new_content`` 与它的哈希 ``new_hash``（写后校验）；
- 统一 Diff（在 LF 规范化的文本上计算，界面用于展示）。

计划的生成只读取文件并写入数据库，不改动用户的任何文件。

支持两种修改方式（每个文件只能选一种）：
- ``edits``：若干“精确替换”。每处原文必须在文件中恰好出现一次，否则拒绝——模型给出的原文若出现多次，
  无法确定该改哪一处，宁可不改；
- ``new_content``：整文件新内容。
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from repopilot.core.paths import resolve_inside, to_relpath
from repopilot.db.models import File
from repopilot.edit.diff_builder import (
    build_unified_diff,
    detect_newline,
    diff_stats,
    normalize_newlines,
    restore_newlines,
)
from repopilot.exceptions import EditError, InvalidArgumentError

UTF8 = "utf-8"
UTF8_SIG = "utf-8-sig"
BOM = b"\xef\xbb\xbf"
MAX_FILES_PER_CHANGESET = 20
MAX_EDIT_TEXT_CHARS = 100_000
MAX_FILE_CHARS = 1_000_000


@dataclass(frozen=True)
class PlannedFile:
    rel_path: str
    old_hash: str
    new_hash: str
    encoding: str
    # 按文件原有换行风格保存的文本（界面 before/after 展示用）
    old_content: str
    new_content: str
    diff_text: str
    additions: int
    deletions: int

    @property
    def new_bytes(self) -> bytes:
        return self.new_content.encode(self.encoding)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_text_file(path) -> tuple[str, str, str]:
    """读取文本文件，返回 (去掉 BOM 的文本, 换行符, 编码名)。非 UTF-8 文件拒绝修改。"""
    raw = path.read_bytes()
    has_bom = raw.startswith(BOM)
    try:
        text = raw.decode(UTF8_SIG)
    except UnicodeDecodeError as exc:
        raise EditError(f"文件不是 UTF-8 编码，暂不支持自动修改: {path.name}") from exc
    return text, detect_newline(text), UTF8_SIG if has_bom else UTF8


def apply_edits(content: str, edits: Sequence[dict[str, Any]], rel_path: str) -> str:
    """依次应用精确替换。每处原文必须恰好出现一次。``content`` 应为已规范为 LF 的文本。"""
    for index, edit in enumerate(edits):
        old_text = normalize_newlines(edit["old_text"])
        new_text = normalize_newlines(edit["new_text"])
        if not old_text:
            raise EditError(
                f"{rel_path}: 第 {index + 1} 处修改的原文为空",
                details={"path": rel_path, "edit": index, "reason": "empty_old_text"},
            )
        count = content.count(old_text)
        if count == 0:
            raise EditError(
                f"{rel_path}: 第 {index + 1} 处修改要替换的原文在文件中找不到",
                details={
                    "path": rel_path,
                    "edit": index,
                    "reason": "not_found",
                    "old_text": old_text[:200],
                },
            )
        if count > 1:
            raise EditError(
                f"{rel_path}: 第 {index + 1} 处修改的原文出现了 {count} 次，无法确定替换哪一处，"
                "请提供更长的、唯一的上下文",
                details={
                    "path": rel_path,
                    "edit": index,
                    "reason": "ambiguous",
                    "count": count,
                    "old_text": old_text[:200],
                },
            )
        content = content.replace(old_text, new_text, 1)
    return content


def _validate_change(raw: dict[str, Any], index: int) -> None:
    if not isinstance(raw, dict):
        raise InvalidArgumentError(f"第 {index + 1} 个修改不是对象")
    path = raw.get("path")
    if not isinstance(path, str) or not path.strip():
        raise InvalidArgumentError(f"第 {index + 1} 个修改缺少 path", details={"change": index})
    has_edits = "edits" in raw
    has_content = "new_content" in raw
    if has_edits == has_content:
        raise InvalidArgumentError(
            f"{path}: 必须且只能提供 edits（精确替换）或 new_content（整文件内容）之一",
            details={"path": path, "change": index},
        )
    if has_edits:
        edits = raw["edits"]
        if not isinstance(edits, list) or not edits:
            raise InvalidArgumentError(f"{path}: edits 不能为空", details={"path": path})
        for edit in edits:
            if (
                not isinstance(edit, dict)
                or not isinstance(edit.get("old_text"), str)
                or not isinstance(edit.get("new_text"), str)
            ):
                raise InvalidArgumentError(f"{path}: edits 中的每一项都需要 old_text 与 new_text")
            if (
                len(edit["old_text"]) > MAX_EDIT_TEXT_CHARS
                or len(edit["new_text"]) > MAX_EDIT_TEXT_CHARS
            ):
                raise InvalidArgumentError(f"{path}: 单处修改的文本过长")
    elif not isinstance(raw["new_content"], str):
        raise InvalidArgumentError(f"{path}: new_content 必须是文本")


class EditPlanner:
    def __init__(self, project_id: int) -> None:
        self._project_id = project_id

    def plan(
        self,
        session: Session,
        root,
        changes: Sequence[dict[str, Any]],
    ) -> list[PlannedFile]:
        """校验修改请求并生成逐文件计划。任何一处不合法都会整体拒绝，不会产生部分计划。"""
        if not changes:
            raise InvalidArgumentError("修改列表不能为空")
        if len(changes) > MAX_FILES_PER_CHANGESET:
            raise InvalidArgumentError(
                f"一个变更集最多包含 {MAX_FILES_PER_CHANGESET} 个文件",
                details={"max": MAX_FILES_PER_CHANGESET},
            )
        planned: dict[str, PlannedFile] = {}
        for index, raw in enumerate(changes):
            _validate_change(raw, index)
            rel_path = to_relpath(resolve_inside(root, raw["path"]), root)
            if rel_path in planned:
                raise InvalidArgumentError(
                    f"同一文件出现多次: {rel_path}", details={"path": rel_path}
                )
            planned[rel_path] = self._plan_file(session, root, rel_path, raw)
        return list(planned.values())

    def _plan_file(
        self, session: Session, root, rel_path: str, change: dict[str, Any]
    ) -> PlannedFile:
        # 与 read_file 工具一致：只能修改已索引的文件，敏感文件即使在仓库内也不可触碰
        indexed = session.scalar(
            select(File.id).where(File.rel_path == rel_path, File.project_id == self._project_id)
        )
        if indexed is None:
            raise EditError(f"文件未被索引，不能修改: {rel_path}", details={"path": rel_path})
        path = resolve_inside(root, rel_path)
        raw_bytes = path.read_bytes()
        text, newline, encoding = read_text_file(path)
        if len(text) > MAX_FILE_CHARS:
            raise EditError(f"文件过大，暂不支持自动修改: {rel_path}")
        old_normalized = normalize_newlines(text)
        if "new_content" in change:
            if len(change["new_content"]) > MAX_FILE_CHARS:
                raise EditError(f"新内容过大: {rel_path}")
            new_normalized = normalize_newlines(change["new_content"])
        else:
            new_normalized = apply_edits(old_normalized, change["edits"], rel_path)
        new_text = restore_newlines(new_normalized, newline)
        new_bytes = new_text.encode(encoding)
        if new_bytes == raw_bytes:
            raise EditError(f"修改没有产生任何变化: {rel_path}", details={"path": rel_path})
        diff = build_unified_diff(old_normalized, new_normalized, rel_path)
        stats = diff_stats(diff)
        return PlannedFile(
            rel_path=rel_path,
            old_hash=sha256_hex(raw_bytes),
            new_hash=sha256_hex(new_bytes),
            encoding=encoding,
            old_content=text,
            new_content=new_text,
            diff_text=diff,
            additions=stats.added,
            deletions=stats.removed,
        )
