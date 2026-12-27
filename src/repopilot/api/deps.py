"""API 依赖：从应用状态取出服务对象，并为每个请求提供一个事务会话。"""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import Request
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from repopilot.db.session import session_scope
from repopilot.services.agent_service import AgentService
from repopilot.services.chat_service import ChatService
from repopilot.services.edit_service import EditService
from repopilot.services.project_service import ProjectService
from repopilot.services.search_service import SearchService


def get_engine(request: Request) -> Engine:
    return request.app.state.engine


def get_service(request: Request) -> ProjectService:
    return request.app.state.project_service


def get_search_service(request: Request) -> SearchService:
    return request.app.state.search_service


def get_chat_service(request: Request) -> ChatService:
    return request.app.state.chat_service


def get_agent_service(request: Request) -> AgentService:
    return request.app.state.agent_service


def get_edit_service(request: Request) -> EditService:
    return request.app.state.edit_service


def get_session(request: Request) -> Iterator[Session]:
    """每个请求一个事务：处理函数正常结束时提交，抛出异常时回滚。"""
    with session_scope(get_engine(request)) as session:
        yield session
