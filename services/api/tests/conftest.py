from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.factory import create_app

BOOTSTRAP_EMAIL = "admin@zhishi.local"
BOOTSTRAP_PASSWORD = "zhishi-2026"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        app_env="test",
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        data_dir=tmp_path / "data",
        weknora_mock_mode=True,
        weknora_base_url="",
        weknora_api_key="",
        weknora_default_kb_id="demo-kb",
        bootstrap_email=BOOTSTRAP_EMAIL,
        bootstrap_password=BOOTSTRAP_PASSWORD,
        # 多数用例关心的是处理结果，不是排队过程：请求内同步跑完，
        # 语义与改造前一致。队列自身的行为由 test_jobs.py 单独验证。
        job_inline=True,
    )


@pytest.fixture
def app(settings: Settings):
    application = create_app(settings)
    yield application
    application.state.engine.dispose()


@pytest.fixture
def client(app) -> TestClient:
    """默认登录引导阶段创建的管理员账号，业务用例不必关心登录细节。"""
    with TestClient(app) as test_client:
        response = test_client.post(
            "/api/v1/auth/login",
            json={"email": BOOTSTRAP_EMAIL, "password": BOOTSTRAP_PASSWORD},
        )
        assert response.status_code == 200, response.text
        yield test_client


@pytest.fixture
def anonymous_client(app) -> TestClient:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def tenant_factory(app) -> Callable[..., TestClient]:
    """按需创建独立工作区的客户端，用于验证跨租户隔离。"""
    created: list[TestClient] = []

    def factory(workspace_name: str = "第二个工作区", email: str = "second@example.com"):
        new_client = TestClient(app)
        response = new_client.post(
            "/api/v1/auth/register",
            json={
                "email": email,
                "password": "Passw0rd123",
                "workspace_name": workspace_name,
            },
        )
        assert response.status_code == 201, response.text
        created.append(new_client)
        return new_client

    yield factory
    for item in created:
        item.close()
