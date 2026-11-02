from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import auth, batches, integrations, members, meta, sources, workspaces
from app.config import Settings, get_settings
from app.db import Base, build_engine, build_session_factory
from app.migrations import upgrade_schema
from app.schemas import HealthResponse
from app.services.accounts import bootstrap
from app.services.jobs import start_workers, stop_workers
from app.services.sources import start_scheduler, stop_scheduler


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or get_settings()
    app_settings.ensure_directories()
    engine = build_engine(app_settings.database_url)
    session_factory = build_session_factory(engine)
    Base.metadata.create_all(engine)
    upgrade_schema(engine)
    bootstrap(session_factory, app_settings)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        # worker 跟着应用生命周期走：随进程启动、随进程退出。
        # 进程被杀之后，任务靠租约超时回收到队列，不会永久卡住。
        workers = start_workers(application.state.session_factory, application.state.settings)
        application.state.job_workers = workers
        # 周期数据源靠这个线程把到期的排进队列；到期时间在库里，重启后能补跑。
        scheduler = start_scheduler(
            application.state.session_factory, application.state.settings
        )
        application.state.source_scheduler = scheduler
        try:
            yield
        finally:
            stop_scheduler(scheduler)
            stop_workers(workers)

    app = FastAPI(
        title=app_settings.app_name,
        version="0.1.0",
        description="把原始资料加工成可供 WeKnora 和 AI Agent 使用的知识数据。",
        lifespan=lifespan,
    )
    app.state.settings = app_settings
    app.state.engine = engine
    app.state.session_factory = session_factory

    app.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(auth.router, prefix=app_settings.api_prefix)
    app.include_router(workspaces.router, prefix=app_settings.api_prefix)
    app.include_router(members.router, prefix=app_settings.api_prefix)
    app.include_router(meta.router, prefix=app_settings.api_prefix)
    app.include_router(batches.router, prefix=app_settings.api_prefix)
    app.include_router(integrations.router, prefix=app_settings.api_prefix)
    app.include_router(sources.router, prefix=app_settings.api_prefix)

    @app.get("/health", response_model=HealthResponse, tags=["system"])
    def health() -> dict:
        return {
            "status": "ok",
            "app": app_settings.app_name,
            "environment": app_settings.app_env,
        }

    @app.get(f"{app_settings.api_prefix}/health", response_model=HealthResponse, tags=["system"])
    def api_health() -> dict:
        return {
            "status": "ok",
            "app": app_settings.app_name,
            "environment": app_settings.app_env,
        }

    return app

