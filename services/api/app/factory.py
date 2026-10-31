from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import auth, batches, integrations, members, meta
from app.config import Settings, get_settings
from app.db import Base, build_engine, build_session_factory
from app.migrations import upgrade_schema
from app.schemas import HealthResponse
from app.services.accounts import bootstrap


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or get_settings()
    app_settings.ensure_directories()
    engine = build_engine(app_settings.database_url)
    session_factory = build_session_factory(engine)
    Base.metadata.create_all(engine)
    upgrade_schema(engine)
    bootstrap(session_factory, app_settings)

    app = FastAPI(
        title=app_settings.app_name,
        version="0.1.0",
        description="把原始资料加工成可供 WeKnora 和 AI Agent 使用的知识数据。",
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
    app.include_router(members.router, prefix=app_settings.api_prefix)
    app.include_router(meta.router, prefix=app_settings.api_prefix)
    app.include_router(batches.router, prefix=app_settings.api_prefix)
    app.include_router(integrations.router, prefix=app_settings.api_prefix)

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

