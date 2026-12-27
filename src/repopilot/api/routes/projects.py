"""项目、文件、代码块、符号与导入关系接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from repopilot.api.deps import get_engine, get_search_service, get_service, get_session
from repopilot.api.schemas import (
    ChunkOut,
    FileContentOut,
    FileOut,
    ImportEdgeOut,
    ImportProjectOut,
    ImportProjectRequest,
    IndexStatsOut,
    ProjectOut,
    ReindexOut,
    TrustRequest,
    VectorSyncOut,
)
from repopilot.db.models import CodeChunk
from repopilot.db.session import session_scope
from repopilot.services.project_service import ProjectService
from repopilot.services.search_service import SearchService

router = APIRouter(prefix="/api/projects", tags=["projects"])


def _chunk_out(chunk: CodeChunk, *, include_content: bool) -> ChunkOut:
    return ChunkOut(
        id=chunk.id,
        file_id=chunk.file_id,
        lang=chunk.lang,
        kind=chunk.kind,
        name=chunk.name,
        qualified_name=chunk.qualified_name,
        start_line=chunk.start_line,
        end_line=chunk.end_line,
        content=chunk.content if include_content else None,
        content_hash=chunk.content_hash,
        signature=chunk.signature,
        docstring=chunk.docstring,
        parent=chunk.parent,
        rel_path=chunk.file.rel_path,
    )


def _vector_sync_out(stats) -> VectorSyncOut | None:
    return None if stats is None else VectorSyncOut(**stats.__dict__)


# ---------- 项目 ----------


@router.post("", response_model=ImportProjectOut, status_code=201)
def import_project(
    body: ImportProjectRequest,
    request: Request,
    service: ProjectService = Depends(get_service),
    search: SearchService = Depends(get_search_service),
) -> ImportProjectOut:
    engine = get_engine(request)
    with session_scope(engine) as session:
        project = ProjectOut.model_validate(
            service.import_project(
                session,
                root_path=body.root_path,
                name=body.name,
                trust_code_execution=body.trust_code_execution,
            )
        )
    # 代码索引已提交；向量同步在其后进行，失败不影响已提交的索引（结果中会说明）
    sync = search.sync_vectors(engine, project.id)
    return ImportProjectOut(**project.model_dump(), vector_sync=_vector_sync_out(sync))


@router.get("", response_model=list[ProjectOut])
def list_projects(
    session: Session = Depends(get_session),
    service: ProjectService = Depends(get_service),
) -> list[ProjectOut]:
    return [ProjectOut.model_validate(p) for p in service.list_projects(session)]


@router.get("/{project_id}", response_model=ProjectOut)
def get_project(
    project_id: int,
    session: Session = Depends(get_session),
    service: ProjectService = Depends(get_service),
) -> ProjectOut:
    return ProjectOut.model_validate(service.get_project(session, project_id))


@router.delete("/{project_id}", status_code=204)
def delete_project(
    project_id: int,
    request: Request,
    service: ProjectService = Depends(get_service),
    search: SearchService = Depends(get_search_service),
) -> None:
    engine = get_engine(request)
    with session_scope(engine) as session:
        service.delete_project(session, project_id)
    search.remove_vectors(project_id)


@router.post("/{project_id}/reindex", response_model=ReindexOut)
def reindex(
    project_id: int,
    request: Request,
    service: ProjectService = Depends(get_service),
    search: SearchService = Depends(get_search_service),
) -> ReindexOut:
    engine = get_engine(request)
    with session_scope(engine) as session:
        project, stats = service.reindex(session, project_id)
        out = ReindexOut(
            project=ProjectOut.model_validate(project), stats=IndexStatsOut(**stats.__dict__)
        )
    out.vector_sync = _vector_sync_out(search.sync_vectors(engine, project_id))
    return out


@router.post("/{project_id}/trust", response_model=ProjectOut)
def set_trust(
    project_id: int,
    body: TrustRequest,
    session: Session = Depends(get_session),
    service: ProjectService = Depends(get_service),
) -> ProjectOut:
    """由用户显式开启或关闭“允许在该项目中运行 pytest / ruff”。"""
    return ProjectOut.model_validate(
        service.set_trust(session, project_id, body.trust_code_execution)
    )


# ---------- 文件 ----------


@router.get("/{project_id}/files", response_model=list[FileOut])
def list_files(
    project_id: int,
    prefix: str | None = Query(default=None),
    suffix: str | None = Query(default=None),
    session: Session = Depends(get_session),
    service: ProjectService = Depends(get_service),
) -> list[FileOut]:
    files = service.list_files(session, project_id, prefix=prefix, suffix=suffix)
    return [FileOut.model_validate(f) for f in files]


@router.get("/{project_id}/files/tree")
def file_tree(
    project_id: int,
    session: Session = Depends(get_session),
    service: ProjectService = Depends(get_service),
) -> dict:
    return service.file_tree(session, project_id)


@router.get("/{project_id}/files/content", response_model=FileContentOut)
def file_content(
    project_id: int,
    path: str = Query(min_length=1),
    session: Session = Depends(get_session),
    service: ProjectService = Depends(get_service),
) -> FileContentOut:
    file, content, stale = service.read_file(session, project_id, path)
    return FileContentOut(
        rel_path=file.rel_path, content=content, parse_status=file.parse_status, stale=stale
    )


# ---------- 代码块与符号 ----------


@router.get("/{project_id}/chunks", response_model=list[ChunkOut])
def list_chunks(
    project_id: int,
    file: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    session: Session = Depends(get_session),
    service: ProjectService = Depends(get_service),
) -> list[ChunkOut]:
    """代码块列表不含代码内容，需要内容时读取单个代码块。"""
    return [
        _chunk_out(c, include_content=False)
        for c in service.list_chunks(session, project_id, file=file, kind=kind)
    ]


@router.get("/{project_id}/chunks/{chunk_id}", response_model=ChunkOut)
def get_chunk(
    project_id: int,
    chunk_id: int,
    session: Session = Depends(get_session),
    service: ProjectService = Depends(get_service),
) -> ChunkOut:
    return _chunk_out(service.get_chunk(session, project_id, chunk_id), include_content=True)


@router.get("/{project_id}/symbols", response_model=list[ChunkOut])
def find_symbols(
    project_id: int,
    q: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    session: Session = Depends(get_session),
    service: ProjectService = Depends(get_service),
) -> list[ChunkOut]:
    return [
        _chunk_out(c, include_content=False)
        for c in service.find_symbols(session, project_id, q=q, kind=kind)
    ]


@router.get("/{project_id}/symbols/{qualified_name:path}", response_model=list[ChunkOut])
def get_symbol(
    project_id: int,
    qualified_name: str,
    start_line: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
    service: ProjectService = Depends(get_service),
) -> list[ChunkOut]:
    """按全限定名取符号定义，例如 ``pkg.auth.login``。"""
    return [
        _chunk_out(c, include_content=True)
        for c in service.get_symbol(session, project_id, qualified_name, start_line=start_line)
    ]


# ---------- 导入关系 ----------


@router.get("/{project_id}/imports", response_model=list[ImportEdgeOut])
def list_imports(
    project_id: int,
    file: str | None = Query(default=None),
    session: Session = Depends(get_session),
    service: ProjectService = Depends(get_service),
) -> list[ImportEdgeOut]:
    return [ImportEdgeOut(**e) for e in service.list_imports(session, project_id, file=file)]
