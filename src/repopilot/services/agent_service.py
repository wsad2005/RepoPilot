"""Agent 任务服务：创建任务、交给后台线程执行、查询运行状态与轨迹、取消、中断恢复。

执行模型是“提交任务 → 轮询轨迹”：接口创建任务记录后立即返回，任务在一个很小的线程池里执行；
每一步都由运行器立即写入数据库，因此前端通过 ``GET .../steps?after=`` 就能看到逐步推进的过程。

取消通过每个任务一个 ``RunControl`` 开关实现，只在当前进程内有效。进程重启后仍在进行中的任务
无法继续，启动时统一标记为失败（``interrupted``）。
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from repopilot.agent.registry import ToolRegistry, build_tool_registry
from repopilot.agent.runner import AgentRunner, RunControl
from repopilot.agent.states import (
    ACTIVE_STATES,
    ERROR_INTERNAL,
    ERROR_INTERRUPTED,
    TERMINAL_STATES,
    AgentState,
)
from repopilot.config import Settings
from repopilot.db.models import AgentRun, AgentStep, Project, utcnow_iso
from repopilot.db.session import session_scope
from repopilot.exceptions import ConflictError, NotFoundError
from repopilot.llm.client import LLMClient
from repopilot.logging_config import get_logger

_logger = get_logger(__name__)
MAX_WORKERS = 2


class AgentService:
    def __init__(
        self,
        settings: Settings,
        engine: Engine,
        *,
        llm_client: LLMClient | None = None,
        http_client: httpx.Client | None = None,
        registry: ToolRegistry | None = None,
    ) -> None:
        self.settings = settings
        self._engine = engine
        self._llm = llm_client
        self._http_client = http_client
        self._registry = registry or build_tool_registry()
        self._executor = ThreadPoolExecutor(
            max_workers=MAX_WORKERS, thread_name_prefix="repopilot-agent"
        )
        self._controls: dict[int, RunControl] = {}
        self._lock = threading.Lock()

    @property
    def registry(self) -> ToolRegistry:
        return self._registry

    def _get_llm(self) -> LLMClient:
        if self._llm is None:
            self._llm = LLMClient.from_settings(self.settings, http_client=self._http_client)
        return self._llm

    # ---------- 创建与执行 ----------

    def create_run(self, session: Session, project_id: int, task: str) -> AgentRun:
        """创建一条待执行的任务记录。在创建前确认大模型已配置，避免创建后立刻失败。"""
        if session.get(Project, project_id) is None:
            raise NotFoundError(f"项目不存在: {project_id}")
        self._get_llm()
        run = AgentRun(project_id=project_id, task=task, status=AgentState.PENDING)
        session.add(run)
        session.flush()
        return run

    def submit(self, run_id: int) -> None:
        """把任务交给后台线程。调用方必须已经提交了创建任务的记录。"""
        control = RunControl()
        with self._lock:
            self._controls[run_id] = control
        self._executor.submit(self._execute, run_id, control)

    def _execute(self, run_id: int, control: RunControl) -> None:
        try:
            outcome = AgentRunner(
                settings=self.settings,
                llm=self._get_llm(),
                registry=self._registry,
                engine=self._engine,
                run_id=run_id,
                control=control,
            ).run()
            _logger.info("Agent 任务结束 run_id=%s status=%s", run_id, outcome.status)
        except Exception:
            _logger.exception("Agent 任务执行时发生未预期的错误 run_id=%s", run_id)
            self._mark_failed(run_id, ERROR_INTERNAL, "任务执行时发生内部错误")
        finally:
            with self._lock:
                self._controls.pop(run_id, None)

    def _mark_failed(self, run_id: int, code: str, message: str) -> None:
        try:
            with session_scope(self._engine) as session:
                run = session.get(AgentRun, run_id)
                if run is not None and run.status in ACTIVE_STATES:
                    run.status = AgentState.FAILED
                    run.error = json.dumps({"code": code, "message": message}, ensure_ascii=False)
                    run.finished_at = utcnow_iso()
        except Exception:
            # 记录失败不应再抛出，否则后台线程会静默丢失这个错误
            _logger.exception("标记任务失败状态时出错 run_id=%s", run_id)

    # ---------- 查询 ----------

    def get_run(self, session: Session, run_id: int) -> AgentRun:
        run = session.get(AgentRun, run_id)
        if run is None:
            raise NotFoundError(f"任务不存在: {run_id}")
        return run

    def list_steps(self, session: Session, run_id: int, *, after: int = 0) -> list[AgentStep]:
        """按序号增量拉取步骤：返回序号大于 ``after`` 的全部步骤。"""
        self.get_run(session, run_id)
        stmt = (
            select(AgentStep)
            .where(AgentStep.run_id == run_id, AgentStep.seq > after)
            .order_by(AgentStep.seq)
        )
        return list(session.scalars(stmt))

    # ---------- 取消与恢复 ----------

    def cancel(self, session: Session, run_id: int) -> AgentRun:
        """请求取消。正在执行的任务在下一个检查点结束；未在执行的任务直接标记为已取消。"""
        run = self.get_run(session, run_id)
        if run.status in TERMINAL_STATES:
            raise ConflictError(
                f"任务已结束（{run.status}），无法取消", details={"status": run.status}
            )
        with self._lock:
            control = self._controls.get(run_id)
        if control is not None:
            control.cancel()
        else:
            # 不在本进程的执行队列里（例如服务重启前创建的任务），没有线程会再去更新它
            run.status = AgentState.CANCELLED
            run.finished_at = utcnow_iso()
        return run

    def recover_interrupted_runs(self) -> int:
        """启动时调用：上次进程退出时仍在进行中的任务无法继续，统一标记为失败。返回处理数量。"""
        active = [str(state) for state in ACTIVE_STATES]
        with session_scope(self._engine) as session:
            runs = session.scalars(select(AgentRun).where(AgentRun.status.in_(active))).all()
            now = utcnow_iso()
            for run in runs:
                run.status = AgentState.FAILED
                run.error = json.dumps(
                    {"code": ERROR_INTERRUPTED, "message": "服务重启，任务未完成"},
                    ensure_ascii=False,
                )
                run.finished_at = now
            return len(runs)

    def shutdown(self) -> None:
        """应用退出时调用：通知所有执行中的任务尽快结束，不再接受新任务。"""
        with self._lock:
            controls = list(self._controls.values())
        for control in controls:
            control.cancel()
        self._executor.shutdown(wait=False)
