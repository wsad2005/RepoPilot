"""会话与问答接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from repopilot.api.deps import get_chat_service, get_session
from repopilot.api.schemas import (
    AskRequest,
    AskResponse,
    CitationOut,
    ConversationOut,
    ConversationWithCountOut,
    CreateConversationRequest,
    MessageOut,
    SearchWarningOut,
)
from repopilot.services.chat_service import ChatService

project_router = APIRouter(prefix="/api/projects", tags=["conversations"])
router = APIRouter(prefix="/api/conversations", tags=["conversations"])


# ---------- 会话 ----------


@project_router.post("/{project_id}/conversations", response_model=ConversationOut, status_code=201)
def create_conversation(
    project_id: int,
    body: CreateConversationRequest,
    session: Session = Depends(get_session),
    service: ChatService = Depends(get_chat_service),
) -> ConversationOut:
    return ConversationOut.model_validate(
        service.create_conversation(session, project_id, title=body.title)
    )


@project_router.get("/{project_id}/conversations", response_model=list[ConversationWithCountOut])
def list_conversations(
    project_id: int,
    session: Session = Depends(get_session),
    service: ChatService = Depends(get_chat_service),
) -> list[ConversationWithCountOut]:
    rows = service.list_conversations(session, project_id)
    return [
        ConversationWithCountOut(
            **ConversationOut.model_validate(conversation).model_dump(), message_count=count
        )
        for conversation, count in rows
    ]


@router.get("/{conversation_id}", response_model=ConversationOut)
def get_conversation(
    conversation_id: int,
    session: Session = Depends(get_session),
    service: ChatService = Depends(get_chat_service),
) -> ConversationOut:
    return ConversationOut.model_validate(service.get_conversation(session, conversation_id))


@router.delete("/{conversation_id}", status_code=204)
def delete_conversation(
    conversation_id: int,
    session: Session = Depends(get_session),
    service: ChatService = Depends(get_chat_service),
) -> None:
    service.delete_conversation(session, conversation_id)


@router.get("/{conversation_id}/messages", response_model=list[MessageOut])
def list_messages(
    conversation_id: int,
    session: Session = Depends(get_session),
    service: ChatService = Depends(get_chat_service),
) -> list[MessageOut]:
    return [MessageOut.model_validate(m) for m in service.list_messages(session, conversation_id)]


# ---------- 问答 ----------


@router.post("/{conversation_id}/messages", response_model=AskResponse)
def ask(
    conversation_id: int,
    body: AskRequest,
    session: Session = Depends(get_session),
    service: ChatService = Depends(get_chat_service),
) -> AskResponse:
    """提一个问题并得到回答。这是一个同步接口，会等待模型返回，耗时取决于模型服务。"""
    result = service.ask(session, conversation_id, body.content)
    return AskResponse(
        answer=result.answer,
        citations=[CitationOut(**c.to_dict()) for c in result.citations],
        retrieval_mode=result.retrieval_mode,
        context_chunks=result.context_chunks,
        warnings=[
            SearchWarningOut(code=code, message=message) for code, message in result.warnings
        ],
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
    )
