"""代码检索接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from repopilot.api.deps import get_search_service, get_session
from repopilot.api.schemas import SearchHitOut, SearchRequest, SearchResponse, SearchWarningOut
from repopilot.services.search_service import SearchService

router = APIRouter(prefix="/api/projects", tags=["search"])


@router.post("/{project_id}/search", response_model=SearchResponse)
def search(
    project_id: int,
    body: SearchRequest,
    session: Session = Depends(get_session),
    service: SearchService = Depends(get_search_service),
) -> SearchResponse:
    """检索项目代码。响应中的 ``retrieval_mode`` 是实际使用的模式，``warnings`` 说明任何降级。"""
    result = service.search(session, project_id, body.query, top_k=body.top_k, mode=body.mode)
    return SearchResponse(
        retrieval_mode=result.retrieval_mode,
        requested_mode=result.requested_mode,
        tokens=list(result.tokens),
        warnings=[
            SearchWarningOut(code=code, message=message) for code, message in result.warnings
        ],
        results=[SearchHitOut(**hit.__dict__) for hit in result.hits],
    )
