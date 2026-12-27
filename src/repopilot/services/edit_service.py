"""代码修改服务：变更集的创建、查看、应用、拒绝与恢复。

状态流转::

    pending ──apply──▶ applied ──rollback──▶ rolled_back
      │                    │
      └──reject──▶ rejected └──写入失败──▶ failed（已写入的文件会尝试恢复，结果逐文件记录）

安全约束（SECURITY_DESIGN.md 第 5 节）：
- 未确认不写文件：``apply`` 必须原样带回创建变更集时生成的 ``confirm_token``，把确认绑定到
  用户看到的那一版 Diff；状态不是 ``pending`` 的变更集不能再次应用。
- 文件在确认后发生变化时拒绝覆盖：应用前比对每个文件的当前哈希与生成 Diff 时的 ``old_hash``。
- 工作区有未提交改动时需要用户额外确认（``confirm_dirty_worktree``）。
- 备份 → 原子写入 → 写后校验；任何失败都如实记录逐文件结果，不把部分成功当作全部成功。

文件写入不在数据库事务内：本服务先做文件操作，再更新记录；数据库提交失败时文件可能已写入，
此时变更集仍是 ``pending``，再次应用会因哈希不一致被拒绝，不会覆盖任何内容。

同一变更集的应用、恢复、拒绝在进程内串行执行：两个请求同时应用同一个变更集时，后到的请求
必须看到先到的结果（已被应用 → 拒绝），否则它会用修改后的内容覆盖备份，恢复时把修改写回去。
这把锁只在一个进程内有效，因此 RepoPilot 只支持单进程运行（uvicorn 单 worker）。
"""

from __future__ import annotations

import hmac
import json
import secrets
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from repopilot.config import Settings
from repopilot.core.paths import resolve_inside, resolve_root
from repopilot.db.models import AgentRun, ChangeFile, ChangeSet, Project, utcnow_iso
from repopilot.edit.applier import (
    STATUS_BACKUP_FAILED,
    STATUS_RESTORE_FAILED,
    STATUS_RESTORED,
    STATUS_SKIPPED_MODIFIED,
    STATUS_UNCHANGED,
    STATUS_WRITE_FAILED,
    Applier,
    FileResult,
)
from repopilot.edit.diff_builder import diff_stats
from repopilot.edit.git_state import GitStatus, read_git_status
from repopilot.edit.planner import EditPlanner, PlannedFile, sha256_hex
from repopilot.exceptions import (
    ApplyFailedError,
    BackupFailedError,
    ChangeSetStateError,
    DirtyWorktreeError,
    InvalidConfirmTokenError,
    NotFoundError,
    PathSecurityError,
    RollbackFailedError,
    StaleChangesetError,
)
from repopilot.logging_config import get_logger

_logger = get_logger(__name__)

STATUS_PENDING = "pending"
STATUS_APPLIED_SET = "applied"
STATUS_REJECTED = "rejected"
STATUS_ROLLED_BACK = "rolled_back"
STATUS_FAILED = "failed"

BACKUP_DIRNAME = "backups"


def _planned_from(file: ChangeFile) -> PlannedFile:
    stats = diff_stats(file.diff_text)
    return PlannedFile(
        rel_path=file.rel_path,
        old_hash=file.old_hash,
        new_hash=file.new_hash,
        encoding=file.encoding,
        old_content=file.old_content,
        new_content=file.new_content,
        diff_text=file.diff_text,
        additions=stats.added,
        deletions=stats.removed,
    )


def _persist_before_raising(session: Session) -> None:
    """在抛出异常前提交当前会话。

    请求层的会话在异常时会回滚；而应用/恢复失败时的逐文件结果必须保留下来，
    否则界面会把实际已经失败（甚至已经写入又恢复过）的操作显示为“仍在等待确认”。
    """
    session.commit()


def _error_payload(code: str, message: str, results: list[FileResult]) -> dict:
    summary: dict[str, int] = {}
    for result in results:
        summary[result.status] = summary.get(result.status, 0) + 1
    return {
        "code": code,
        "message": message,
        "files": [r.to_dict() for r in results],
        "summary": summary,
    }


class EditService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        # 每个变更集一把锁；锁对象数量与变更集数量相同，本地单用户场景下可以接受
        self._locks: dict[int, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    @contextmanager
    def _serialized(self, changeset_id: int) -> Iterator[None]:
        """同一变更集的状态变更（应用 / 恢复 / 拒绝）一次只执行一个。

        调用方必须在进入后重新读取变更集状态，而不是使用加锁前读到的值。
        """
        with self._locks_guard:
            lock = self._locks.setdefault(changeset_id, threading.Lock())
        with lock:
            yield

    @property
    def backup_root(self) -> Path:
        return self.settings.resolved_data_dir / BACKUP_DIRNAME

    def _applier(self, root: Path) -> Applier:
        return Applier(root=root, backup_root=self.backup_root)

    # ---------- 创建与查看 ----------

    def create_changeset(
        self,
        session: Session,
        project_id: int,
        *,
        plan: str,
        changes: list[dict],
        title: str | None = None,
        run_id: int | None = None,
    ) -> ChangeSet:
        """生成修改计划并以 pending 状态保存。只读取文件、只写数据库，不改动任何文件。"""
        project = session.get(Project, project_id)
        if project is None:
            raise NotFoundError(f"项目不存在: {project_id}")
        if run_id is not None:
            run = session.get(AgentRun, run_id)
            if run is None or run.project_id != project_id:
                raise NotFoundError(f"任务不存在: {run_id}")
        root = resolve_root(project.root_path)
        planned = EditPlanner(project_id).plan(session, root, changes)
        changeset = ChangeSet(
            project_id=project_id,
            run_id=run_id,
            title=(title or "").strip() or f"修改 {len(planned)} 个文件",
            plan=plan,
            status=STATUS_PENDING,
            confirm_token=secrets.token_urlsafe(24),
        )
        session.add(changeset)
        session.flush()
        for item in planned:
            session.add(
                ChangeFile(
                    change_set_id=changeset.id,
                    rel_path=item.rel_path,
                    old_hash=item.old_hash,
                    new_hash=item.new_hash,
                    diff_text=item.diff_text,
                    old_content=item.old_content,
                    new_content=item.new_content,
                    encoding=item.encoding,
                )
            )
        session.flush()
        _logger.info(
            "已创建变更集 id=%s project_id=%s files=%s",
            changeset.id,
            project_id,
            [p.rel_path for p in planned],
        )
        return changeset

    def get_changeset(self, session: Session, changeset_id: int) -> ChangeSet:
        changeset = session.get(ChangeSet, changeset_id)
        if changeset is None:
            raise NotFoundError(f"变更集不存在: {changeset_id}")
        return changeset

    def list_changesets(
        self, session: Session, project_id: int, *, run_id: int | None = None
    ) -> list[ChangeSet]:
        if session.get(Project, project_id) is None:
            raise NotFoundError(f"项目不存在: {project_id}")
        stmt = select(ChangeSet).where(ChangeSet.project_id == project_id)
        if run_id is not None:
            stmt = stmt.where(ChangeSet.run_id == run_id)
        return list(session.scalars(stmt.order_by(ChangeSet.id.desc())))

    def git_status(self, session: Session, project_id: int) -> GitStatus:
        project = session.get(Project, project_id)
        if project is None:
            raise NotFoundError(f"项目不存在: {project_id}")
        return read_git_status(resolve_root(project.root_path))

    # ---------- 应用 ----------

    def apply(
        self,
        session: Session,
        changeset_id: int,
        *,
        confirm_token: str,
        confirm_dirty_worktree: bool = False,
    ) -> ChangeSet:
        with self._serialized(changeset_id):
            # 状态在锁内重新读取：并发的另一个请求可能刚刚应用了这个变更集
            session.expire_all()
            result = self._apply_locked(
                session, changeset_id, confirm_token, confirm_dirty_worktree
            )
            # 状态必须在释放锁之前提交，否则后到的请求可能在提交前读到旧的 pending
            session.commit()
            return result

    def _apply_locked(
        self,
        session: Session,
        changeset_id: int,
        confirm_token: str,
        confirm_dirty_worktree: bool,
    ) -> ChangeSet:
        changeset = self.get_changeset(session, changeset_id)
        if changeset.status != STATUS_PENDING:
            raise ChangeSetStateError(
                f"变更集当前状态为 {changeset.status}，不能应用（只有 pending 状态可以应用）",
                details={"status": changeset.status, "required": STATUS_PENDING},
            )
        if not confirm_token or not hmac.compare_digest(changeset.confirm_token, confirm_token):
            raise InvalidConfirmTokenError(
                "确认令牌不正确：请重新加载变更集，确认看到的是最新一版 Diff 后再应用",
                details={"changeset_id": changeset_id},
            )
        project = session.get(Project, changeset.project_id)
        if project is None:
            raise NotFoundError(f"项目不存在: {changeset.project_id}")
        root = resolve_root(project.root_path)
        files = list(changeset.files)
        planned = [_planned_from(f) for f in files]
        applier = self._applier(root)

        # 1. 过期检查：任何一个文件在生成 Diff 之后有变化，整体拒绝，不写任何文件
        stale = self._stale_files(root, planned)
        if stale:
            raise StaleChangesetError(
                "以下文件在生成 Diff 之后发生了变化，已拒绝覆盖，请重新生成变更集",
                details={"files": stale},
            )
        # 2. 工作区检查：有未提交改动时需要用户额外确认
        status = read_git_status(root)
        if status.is_repo and not status.clean and not confirm_dirty_worktree:
            raise DirtyWorktreeError(
                "工作区存在未提交的改动，应用前请确认这些改动与本次修改无关",
                details={"dirty_paths": list(status.dirty_paths)},
            )
        # 3. 备份：任何一个文件备份失败都不写入
        results = applier.backup(changeset.id, planned)
        if any(r.status == STATUS_BACKUP_FAILED for r in results):
            payload = _error_payload(
                "backup_failed", "备份失败，没有写入任何文件，可以重试应用", results
            )
            changeset.error = json.dumps(payload, ensure_ascii=False)
            changeset.updated_at = utcnow_iso()
            _persist_before_raising(session)
            raise BackupFailedError(payload["message"], details=payload)
        # 4. 写入并校验；失败时恢复已写入的文件，逐文件如实记录
        results = applier.write_all(planned, results)
        for file, result in zip(files, results, strict=True):
            file.backup_path = result.backup_path
        changeset.updated_at = utcnow_iso()
        if any(
            r.status in (STATUS_WRITE_FAILED, STATUS_RESTORE_FAILED, STATUS_BACKUP_FAILED)
            for r in results
        ):
            payload = _error_payload(
                "apply_failed",
                "应用过程中有文件写入失败，已尝试恢复本次写入的文件，请逐文件查看结果",
                results,
            )
            changeset.status = STATUS_FAILED
            changeset.error = json.dumps(payload, ensure_ascii=False)
            changeset.backup_dir = str(applier.backup_dir(changeset.id))
            _persist_before_raising(session)
            raise ApplyFailedError(payload["message"], details=payload)
        changeset.status = STATUS_APPLIED_SET
        changeset.applied_at = changeset.updated_at
        changeset.backup_dir = str(applier.backup_dir(changeset.id))
        changeset.error = None
        _logger.info("变更集已应用 id=%s files=%s", changeset_id, [f.rel_path for f in files])
        return changeset

    def _stale_files(self, root: Path, planned: list[PlannedFile]) -> list[dict]:
        stale: list[dict] = []
        for item in planned:
            try:
                path = resolve_inside(root, item.rel_path)
                current = sha256_hex(path.read_bytes())
            except (NotFoundError, PathSecurityError) as exc:
                stale.append({"path": item.rel_path, "reason": exc.code})
                continue
            if current != item.old_hash:
                stale.append({"path": item.rel_path, "reason": "changed"})
        return stale

    # ---------- 拒绝与恢复 ----------

    def reject(self, session: Session, changeset_id: int) -> ChangeSet:
        with self._serialized(changeset_id):
            session.expire_all()
            changeset = self.get_changeset(session, changeset_id)
            if changeset.status != STATUS_PENDING:
                raise ChangeSetStateError(
                    f"变更集当前状态为 {changeset.status}，不能拒绝（只有 pending 状态可以拒绝）",
                    details={"status": changeset.status, "required": STATUS_PENDING},
                )
            changeset.status = STATUS_REJECTED
            changeset.updated_at = utcnow_iso()
            session.commit()
            return changeset

    def rollback(self, session: Session, changeset_id: int) -> ChangeSet:
        """用备份恢复已应用的变更集。

        文件在应用之后又被改动的，不覆盖（``skipped_modified``）；全部恢复后状态为 ``rolled_back``，
        部分跳过时保持 ``applied`` 并记录 ``rollback_partial``，有恢复失败时同样保持 ``applied``
        并记录 ``rollback_failed``——这样用户可以处理后重试，界面也能逐文件看到真实结果。
        """
        with self._serialized(changeset_id):
            session.expire_all()
            result = self._rollback_locked(session, changeset_id)
            session.commit()
            return result

    def _rollback_locked(self, session: Session, changeset_id: int) -> ChangeSet:
        changeset = self.get_changeset(session, changeset_id)
        if changeset.status != STATUS_APPLIED_SET:
            raise ChangeSetStateError(
                f"变更集当前状态为 {changeset.status}，不能恢复（只有 applied 状态可以恢复）",
                details={"status": changeset.status, "required": STATUS_APPLIED_SET},
            )
        project = session.get(Project, changeset.project_id)
        if project is None:
            raise NotFoundError(f"项目不存在: {changeset.project_id}")
        root = resolve_root(project.root_path)
        applier = self._applier(root)
        results: list[FileResult] = []
        for file in changeset.files:
            item = _planned_from(file)
            result = FileResult(file.rel_path, STATUS_UNCHANGED, backup_path=file.backup_path)
            try:
                current = applier.current_hash(file.rel_path)
            except OSError as exc:
                result.status = STATUS_RESTORE_FAILED
                result.error = f"无法读取文件: {exc}"
                results.append(result)
                continue
            if current == item.old_hash:
                result.status = STATUS_RESTORED  # 已经是应用前的内容
            elif current == item.new_hash:
                applier.restore_one(item, result)
            else:
                result.status = STATUS_SKIPPED_MODIFIED
                result.error = "文件在应用之后又被修改，已跳过，未覆盖"
            results.append(result)
        changeset.updated_at = utcnow_iso()
        if any(r.status == STATUS_RESTORE_FAILED for r in results):
            payload = _error_payload(
                "rollback_failed", "恢复过程中有文件恢复失败，请逐文件查看结果", results
            )
            changeset.error = json.dumps(payload, ensure_ascii=False)
            _persist_before_raising(session)
            raise RollbackFailedError(payload["message"], details=payload)
        if any(r.status == STATUS_SKIPPED_MODIFIED for r in results):
            payload = _error_payload(
                "rollback_partial", "部分文件在应用之后又被修改，已跳过这些文件", results
            )
            changeset.error = json.dumps(payload, ensure_ascii=False)
            return changeset
        changeset.status = STATUS_ROLLED_BACK
        changeset.error = None
        _logger.info("变更集已恢复 id=%s", changeset_id)
        return changeset
