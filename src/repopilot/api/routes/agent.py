"""Agent 任务接口：提交任务、查看状态、增量拉取轨迹、取消。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from repopilot.api.deps import get_agent_service, get_engine, get_session
from repopilot.api.schemas import AgentRunOut, AgentRunRequest, AgentStepOut, AgentStepPageOut
from repopilot.db.session import session_scope
from repopilot.services.agent_service import AgentService

project_router = APIRouter(prefix="/api/projects", tags=["agent"])
router = APIRouter(prefix="/api/agent/runs", tags=["agent"])


@project_router.post("/{project_id}/agent/runs", response_model=AgentRunOut, status_code=202)
def create_run(
    project_id: int,
    body: AgentRunRequest,
    request: Request,
    service: AgentService = Depends(get_agent_service),
) -> AgentRunOut:
    """提交一个研发任务并立即返回任务编号；任务在后台执行，用返回的 id 轮询状态与轨迹。"""
    # 任务记录在一个短事务里创建并提交，之后才交给后台线程，线程看到的一定是已提交的记录
    with session_scope(get_engine(request)) as session:
        run = service.create_run(session, project_id, body.task)
        out = AgentRunOut.model_validate(run)
        run_id = run.id
    service.submit(run_id)
    return out


@router.get("/{run_id}", response_model=AgentRunOut)
def get_run(
    run_id: int,
    session: Session = Depends(get_session),
    service: AgentService = Depends(get_agent_service),
) -> AgentRunOut:
    return AgentRunOut.model_validate(service.get_run(session, run_id))


@router.get("/{run_id}/steps", response_model=AgentStepPageOut)
def list_steps(
    run_id: int,
    after: int = Query(default=0, ge=0, description="只返回序号大于该值的步骤"),
    session: Session = Depends(get_session),
    service: AgentService = Depends(get_agent_service),
) -> AgentStepPageOut:
    """增量拉取执行轨迹。把上一次返回的 ``next_after`` 作为下一次的 ``after``。"""
    steps = service.list_steps(session, run_id, after=after)
    return AgentStepPageOut(
        steps=[AgentStepOut.model_validate(s) for s in steps],
        next_after=steps[-1].seq if steps else after,
    )


@router.post("/{run_id}/cancel", response_model=AgentRunOut)
def cancel_run(
    run_id: int,
    session: Session = Depends(get_session),
    service: AgentService = Depends(get_agent_service),
) -> AgentRunOut:
    """请求取消。正在执行的任务在下一个检查点结束为 cancelled；已结束的任务返回 409。"""
    return AgentRunOut.model_validate(service.cancel(session, run_id))
