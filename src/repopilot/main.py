"""应用工厂与命令行入口。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from repopilot import __version__
from repopilot.api.errors import register_exception_handlers
from repopilot.api.routes import build_router
from repopilot.config import Settings
from repopilot.db.session import create_db_engine, init_db
from repopilot.llm.client import LLMClient
from repopilot.logging_config import get_logger, setup_logging
from repopilot.retrieval.embeddings import EmbeddingProvider
from repopilot.retrieval.vector_store import VectorStore
from repopilot.services.agent_service import AgentService
from repopilot.services.chat_service import ChatService
from repopilot.services.edit_service import EditService
from repopilot.services.project_service import ProjectService
from repopilot.services.search_service import SearchService

_logger = get_logger(__name__)
DB_FILENAME = "repopilot.db"


def create_app(
    settings: Settings | None = None,
    *,
    llm_client: LLMClient | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    vector_store: VectorStore | None = None,
) -> FastAPI:
    """创建并配置应用。settings 为空时从环境变量与 .env 读取。

    ``llm_client``、``embedding_provider``、``vector_store`` 用于替换默认实现（主要是测试）；
    不传时按配置在第一次需要时才创建。
    """
    settings = settings or Settings()
    setup_logging()

    data_dir = settings.resolved_data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(data_dir / DB_FILENAME)
    init_db(engine)
    # 对话与 Embedding 接口共用一个 HTTP 客户端：创建客户端需要加载系统证书，
    # 共用后在启动时只加载一次，并复用连接池。两项服务都未配置时不需要创建
    http_client = (
        httpx.Client() if (settings.llm_configured or settings.embedding_configured) else None
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> Iterator[None]:
        yield
        # 先通知后台任务尽快结束并关闭线程池，再释放数据库与 HTTP 客户端
        agent_service.shutdown()
        engine.dispose()
        if http_client is not None:
            http_client.close()

    app = FastAPI(title="RepoPilot", version=__version__, docs_url="/api/docs", lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.state.project_service = ProjectService(settings)
    search_service = SearchService(
        settings,
        embedding_provider=embedding_provider,
        vector_store=vector_store,
        http_client=http_client,
    )
    app.state.search_service = search_service
    # 问答与检索共用同一个检索服务，保证“检索接口”和“问答”看到的结果一致
    app.state.chat_service = ChatService(
        settings,
        llm_client=llm_client,
        search_service=search_service,
        http_client=http_client,
    )
    # Agent 任务在后台线程执行；服务重启时未完成的任务无法继续，统一标记为失败
    agent_service = AgentService(
        settings,
        engine,
        llm_client=llm_client,
        http_client=http_client,
    )
    recovered = agent_service.recover_interrupted_runs()
    if recovered:
        _logger.warning("上次运行时有 %d 个未完成的 Agent 任务，已标记为失败", recovered)
    app.state.agent_service = agent_service
    # 变更集只读取文件并写数据库；真正写入文件只能通过 apply 接口，且需要用户确认
    app.state.edit_service = EditService(settings)
    register_exception_handlers(app)
    app.include_router(build_router())
    web_dir = Path(__file__).resolve().parents[2] / "web"
    if web_dir.is_dir():
        # 前端静态文件挂在根路径；API 路由已先注册，不会被子路径覆盖
        app.mount("/", StaticFiles(directory=web_dir, html=True), name="web")
    else:
        _logger.warning("未找到前端目录 %s，仅提供 API", web_dir)
    _logger.info("RepoPilot %s 已就绪，数据目录: %s", __version__, data_dir)
    return app


def main() -> None:
    """命令行入口：``repopilot`` 启动本地服务。默认只监听 127.0.0.1。"""
    settings = Settings()
    app = create_app(settings)
    uvicorn.run(app, host=settings.repopilot_host, port=settings.repopilot_port, log_level="info")


if __name__ == "__main__":
    main()
