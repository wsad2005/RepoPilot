"""系统接口：健康检查与对外配置。"""

from __future__ import annotations

from fastapi import APIRouter, Request

from repopilot import __version__
from repopilot.api.deps import get_service
from repopilot.api.schemas import ConfigOut, HealthOut
from repopilot.config import mask_secret
from repopilot.db import fts

router = APIRouter(prefix="/api")


@router.get("/health", response_model=HealthOut)
def health(request: Request) -> HealthOut:
    settings = get_service(request).settings
    return HealthOut(
        status="ok",
        version=__version__,
        schema_version=fts.SCHEMA_VERSION,
        retrieval_mode=settings.effective_retrieval_mode,
    )


@router.get("/config", response_model=ConfigOut)
def config(request: Request) -> ConfigOut:
    settings = get_service(request).settings
    return ConfigOut(
        retrieval_mode=settings.effective_retrieval_mode,
        llm_configured=settings.llm_configured,
        llm_base_url=settings.llm_base_url,
        llm_model=settings.llm_model,
        llm_api_key_masked=mask_secret(settings.llm_api_key),
        embedding_configured=settings.embedding_configured,
        embedding_base_url=settings.embedding_base_url,
        embedding_model=settings.embedding_model,
        embedding_api_key_masked=mask_secret(settings.embedding_api_key),
        data_dir=str(settings.resolved_data_dir),
    )
