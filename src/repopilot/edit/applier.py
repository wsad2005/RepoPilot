"""应用与恢复：备份、原子写入、写后校验，以及任何失败时的逐文件结果。

原则：
- 写入前把原文件复制到 ``<备份根目录>/<changeset_id>/<相对路径>``，目录结构与仓库一致；
- 写入先写临时文件再 ``os.replace()``，不会留下写了一半的文件；
- 每个文件写完后重新读取并校验哈希；
- 任何一个文件写入失败，本次已写入的文件立即从备份恢复。恢复是否成功同样逐文件报告，
  恢复失败的文件保留备份路径，供用户手工恢复。

所有函数都不抛出“部分成功”式的异常：结果以 ``FileResult`` 列表返回，由服务层如实记录与展示。
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from repopilot.edit.planner import PlannedFile, sha256_hex

# 文件状态：
# applied        已写入并校验通过
# unchanged      尚未写入（在它之前或它的写入阶段失败，没有改动过）
# restored       写入过，失败后已从备份恢复并校验
# write_failed   写入失败（文件内容未被改动）
# restore_failed 写入过，但从备份恢复失败——需要用户按备份路径手工处理
# skipped_modified 恢复时文件在应用之后又被改动，拒绝覆盖
# backup_failed  备份失败（尚未写入任何文件）
STATUS_APPLIED = "applied"
STATUS_UNCHANGED = "unchanged"
STATUS_RESTORED = "restored"
STATUS_WRITE_FAILED = "write_failed"
STATUS_RESTORE_FAILED = "restore_failed"
STATUS_SKIPPED_MODIFIED = "skipped_modified"
STATUS_BACKUP_FAILED = "backup_failed"


@dataclass
class FileResult:
    rel_path: str
    status: str
    error: str | None = None
    backup_path: str | None = None

    def to_dict(self) -> dict:
        return {
            "path": self.rel_path,
            "status": self.status,
            "error": self.error,
            "backup_path": self.backup_path,
        }


def summarize(results: list[FileResult]) -> dict[str, int]:
    summary: dict[str, int] = {}
    for result in results:
        summary[result.status] = summary.get(result.status, 0) + 1
    return summary


class Applier:
    def __init__(
        self,
        *,
        root: Path,
        backup_root: Path,
        writer: Callable[[Path, bytes], None] | None = None,
    ) -> None:
        self.root = root
        self.backup_root = backup_root
        # 写入函数可替换，用于测试模拟写入失败
        self._writer = writer or _write_bytes

    # ---------- 备份 ----------

    def backup_dir(self, changeset_id: int) -> Path:
        return self.backup_root / str(changeset_id)

    def backup(self, changeset_id: int, files: list[PlannedFile]) -> list[FileResult]:
        """把每个文件的当前内容复制到备份目录。备份失败的文件标记为 backup_failed，不写入。"""
        results: list[FileResult] = []
        directory = self.backup_dir(changeset_id)
        for planned in files:
            target = directory / planned.rel_path
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(self.root / planned.rel_path, target)
            except OSError as exc:
                results.append(
                    FileResult(planned.rel_path, STATUS_BACKUP_FAILED, error=f"备份失败: {exc}")
                )
                continue
            results.append(FileResult(planned.rel_path, STATUS_UNCHANGED, backup_path=str(target)))
        return results

    # ---------- 应用 ----------

    def write_all(self, files: list[PlannedFile], results: list[FileResult]) -> list[FileResult]:
        """依次写入并校验；任何一步失败都停止，并恢复本次已写入的文件。"""
        for planned, result in zip(files, results, strict=True):
            if result.status != STATUS_UNCHANGED:
                continue  # 备份失败的文件不写入
            try:
                self._write_and_verify(planned)
            except OSError as exc:
                result.status = STATUS_WRITE_FAILED
                result.error = f"写入失败: {exc}"
                # 若文件内容已经被改动（例如替换成功但校验失败），同样需要从备份恢复
                try:
                    if self.current_hash(planned.rel_path) != planned.old_hash:
                        result.status = STATUS_APPLIED
                except OSError:
                    pass
                self.restore_written(files, results)
                break
            result.status = STATUS_APPLIED
        return results

    def _write_and_verify(self, planned: PlannedFile) -> None:
        path = self.root / planned.rel_path
        tmp = path.with_name(f"{path.name}.repopilot-{os.getpid()}.tmp")
        data = planned.new_bytes
        try:
            self._writer(tmp, data)
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
        actual = sha256_hex(path.read_bytes())
        if actual != planned.new_hash:
            raise OSError(f"写入后校验不一致（期望 {planned.new_hash[:12]}，实际 {actual[:12]}）")

    # ---------- 恢复 ----------

    def restore_written(self, files: list[PlannedFile], results: list[FileResult]) -> None:
        """把本次已写入（applied）的文件从备份恢复。"""
        for planned, result in zip(files, results, strict=True):
            if result.status == STATUS_APPLIED:
                self.restore_one(planned, result)

    def restore_one(self, planned: PlannedFile, result: FileResult) -> None:
        """用备份覆盖文件并校验哈希；结果写回 ``result``。"""
        if not result.backup_path:
            result.status = STATUS_RESTORE_FAILED
            result.error = "没有备份文件，无法恢复"
            return
        backup = Path(result.backup_path)
        if not backup.is_file():
            result.status = STATUS_RESTORE_FAILED
            result.error = f"备份文件不存在: {backup}"
            return
        try:
            _write_bytes_atomically(self.root / planned.rel_path, backup.read_bytes())
            actual = sha256_hex((self.root / planned.rel_path).read_bytes())
        except OSError as exc:
            result.status = STATUS_RESTORE_FAILED
            result.error = f"恢复失败: {exc}"
            return
        if actual != planned.old_hash:
            result.status = STATUS_RESTORE_FAILED
            result.error = "恢复后校验不一致，请按备份路径手工核对"
            return
        result.status = STATUS_RESTORED
        result.error = None

    def current_hash(self, rel_path: str) -> str:
        return sha256_hex((self.root / rel_path).read_bytes())


def _write_bytes(path: Path, data: bytes) -> None:
    path.write_bytes(data)


def _write_bytes_atomically(path: Path, data: bytes) -> None:
    tmp = path.with_name(f"{path.name}.repopilot-{os.getpid()}.tmp")
    try:
        _write_bytes(tmp, data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
