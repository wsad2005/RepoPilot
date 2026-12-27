"""路由注册。"""

from __future__ import annotations

from fastapi import APIRouter

from repopilot.api.routes import agent, changes, conversations, projects, search, system


def build_router() -> APIRouter:
    router = APIRouter()
    router.include_router(system.router)
    router.include_router(projects.router)
    router.include_router(search.router)
    router.include_router(conversations.project_router)
    router.include_router(conversations.router)
    router.include_router(agent.project_router)
    router.include_router(agent.router)
    router.include_router(changes.project_router)
    router.include_router(changes.router)
    return router
