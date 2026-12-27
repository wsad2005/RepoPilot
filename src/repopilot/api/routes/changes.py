"""变更集接口：创建、查看、应用、拒绝、恢复，以及工作区状态。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from repopilot.api.deps import get_edit_service, get_engine, get_session
from repopilot.api.schemas import (
    ApplyChangesetRequest,
    ChangeFileOut,
    ChangeSetOut,
    CreateChangesetRequest,
    GitStatusOut,
)
from repopilot.db.session import session_scope
from repopilot.edit.diff_builder import diff_stats
from repopilot.services.edit_service import EditService

project_router = APIRouter(prefix="/api/projects", tags=["changes"])
router = APIRouter(prefix="/api/changesets", tags=["changes"])


def _changeset_out(changeset) -> ChangeSetOut:
    files = []
    for file in changeset.files:
        stats = diff_stats(file.diff_text)
        files.append(
            ChangeFileOut.model_validate(file).model_copy(
                update={"additions": stats.added, "deletions": stats.removed}
            )
        )
    out = ChangeSetOut.model_validate(changeset)
    return out.model_copy(update={"files": files})


@project_router.post("/{project_id}/changesets", response_model=ChangeSetOut, status_code=201)
def create_changeset(
    project_id: int,
    body: CreateChangesetRequest,
    request: Request,
    service: EditService = Depends(get_edit_service),
) -> ChangeSetOut:
    """根据修改请求生成变更集（修改计划 + 逐文件 Diff）。只读文件、只写数据库，不会改动任何文件。"""
    # 变更集在一个短事务里创建并提交，响应中的内容与数据库一致
    with session_scope(get_engine(request)) as session:
        changeset = service.create_changeset(
            session,
            project_id,
            title=body.title,
            plan=body.plan,
            changes=[change.model_dump(exclude_none=True) for change in body.changes],
            run_id=body.run_id,
        )
        out = _changeset_out(changeset)
    return out


@project_router.get("/{project_id}/changesets", response_model=list[ChangeSetOut])
def list_changesets(
    project_id: int,
    run_id: int | None = Query(default=None, description="只看某个任务产生的变更集"),
    session: Session = Depends(get_session),
    service: EditService = Depends(get_edit_service),
) -> list[ChangeSetOut]:
    """项目下的变更集，新创建的在前。"""
    return [_changeset_out(c) for c in service.list_changesets(session, project_id, run_id=run_id)]


@project_router.get("/{project_id}/git/status", response_model=GitStatusOut)
def git_status(
    project_id: int,
    session: Session = Depends(get_session),
    service: EditService = Depends(get_edit_service),
) -> GitStatusOut:
    status = service.git_status(session, project_id)
    return GitStatusOut(
        is_repo=status.is_repo,
        clean=status.clean,
        dirty_paths=list(status.dirty_paths),
        error=status.error,
    )


@router.get("/{changeset_id}", response_model=ChangeSetOut)
def get_changeset(
    changeset_id: int,
    session: Session = Depends(get_session),
    service: EditService = Depends(get_edit_service),
) -> ChangeSetOut:
    return _changeset_out(service.get_changeset(session, changeset_id))


@router.post("/{changeset_id}/apply", response_model=ChangeSetOut)
def apply_changeset(
    changeset_id: int,
    body: ApplyChangesetRequest,
    session: Session = Depends(get_session),
    service: EditService = Depends(get_edit_service),
) -> ChangeSetOut:
    """应用变更集：校验确认令牌、文件未变化、工作区状态后，备份并写入文件。

    写入失败时返回 ``apply_failed``，``details.files`` 逐文件说明哪些已恢复、哪些未变更。
    """
    return _changeset_out(
        service.apply(
            session,
            changeset_id,
            confirm_token=body.confirm_token,
            confirm_dirty_worktree=body.confirm_dirty_worktree,
        )
    )


@router.post("/{changeset_id}/reject", response_model=ChangeSetOut)
def reject_changeset(
    changeset_id: int,
    session: Session = Depends(get_session),
    service: EditService = Depends(get_edit_service),
) -> ChangeSetOut:
    return _changeset_out(service.reject(session, changeset_id))


@router.post("/{changeset_id}/rollback", response_model=ChangeSetOut)
def rollback_changeset(
    changeset_id: int,
    session: Session = Depends(get_session),
    service: EditService = Depends(get_edit_service),
) -> ChangeSetOut:
    """用备份恢复已应用的变更集。应用之后又被修改的文件不会被覆盖，结果逐文件返回。"""
    return _changeset_out(service.rollback(session, changeset_id))
