"""后台任务队列的测试。

这里验证的是队列自身的保证：不阻塞请求、不重复执行、失败退避重试、
崩溃后能回收。处理管线的正确性由其他测试负责。
"""

from __future__ import annotations

import time
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import Settings
from app.factory import create_app
from app.models import Batch, Job, utcnow
from app.services import processing
from app.services.jobs import (
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_SUCCEEDED,
    JobWorker,
    claim,
    recover_stale,
)

EMAIL = "queue@zhishi.local"
PASSWORD = "queue-password-2026"

DOC = """# 勾股定理

直角三角形两直角边的平方和等于斜边的平方。

# 例题

已知两条直角边分别为 3 和 4，求斜边长度。
"""


@pytest.fixture
def queued(tmp_path: Path):
    """异步模式的客户端：worker 线程不启动，由测试手动 tick，避免时序不确定。"""
    settings = Settings(
        app_env="test",
        database_url=f"sqlite:///{tmp_path / 'queue.db'}",
        data_dir=tmp_path / "data",
        weknora_mock_mode=True,
        weknora_default_kb_id="queue-kb",
        bootstrap_email=EMAIL,
        bootstrap_password=PASSWORD,
        job_inline=False,
        job_workers=0,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        login = client.post(
            "/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD}
        )
        assert login.status_code == 200, login.text
        batch = client.post(
            "/api/v1/batches",
            json={
                "name": "队列测试",
                "scope_type": "chain",
                "industry_code": "education",
                "chain_code": "basic-content",
                "enterprise_id": "queue-education",
                "purpose": "education_tutoring",
                "attributes": {
                    "province": "江苏",
                    "grade": "初二",
                    "subject": "数学",
                    "publisher": "江苏凤凰教育出版社",
                },
            },
        )
        assert batch.status_code == 201, batch.text
        batch_id = batch.json()["id"]
        uploaded = client.post(
            f"/api/v1/batches/{batch_id}/assets",
            files=[("files", ("勾股定理.md", DOC.encode("utf-8"), "text/markdown"))],
        )
        assert uploaded.status_code == 200, uploaded.text
        yield client, app, settings, batch_id
    app.state.engine.dispose()


def jobs_of(app) -> list[Job]:
    with app.state.session_factory() as session:
        return list(session.scalars(select(Job).order_by(Job.created_at)))


def test_process_returns_immediately_with_queued_job(queued):
    """发起处理只入队，不在请求里跑管线 —— 这是改造的核心。"""
    client, app, _settings, batch_id = queued
    response = client.post(f"/api/v1/batches/{batch_id}/process")

    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload["inline"] is False
    assert payload["job_status"] == STATUS_QUEUED

    detail = client.get(f"/api/v1/batches/{batch_id}").json()
    assert detail["status"] == "processing"
    assert detail["units"] == [], "请求返回时还不该有知识单元"
    assert detail["job"]["status"] == STATUS_QUEUED


def test_worker_completes_queued_job(queued):
    client, app, settings, batch_id = queued
    client.post(f"/api/v1/batches/{batch_id}/process")

    worker = JobWorker(app.state.session_factory, settings)
    assert worker.tick() is True, "队列里有任务，应该被取走"

    detail = client.get(f"/api/v1/batches/{batch_id}").json()
    assert detail["job"]["status"] == STATUS_SUCCEEDED
    assert detail["job"]["progress"] == 100
    assert detail["status"] in {"ready", "pending_review"}
    assert detail["units"], "处理完成后应该产出知识单元"


def test_worker_returns_false_when_queue_is_empty(queued):
    _client, app, settings, _batch_id = queued
    worker = JobWorker(app.state.session_factory, settings)
    assert worker.tick() is False


def test_duplicate_process_request_is_rejected(queued):
    """用户在界面上多点几次，不能排出几个任务同时重写同一批单元。"""
    client, _app, _settings, batch_id = queued
    first = client.post(f"/api/v1/batches/{batch_id}/process")
    assert first.status_code == 202

    second = client.post(f"/api/v1/batches/{batch_id}/process")
    assert second.status_code == 409
    assert "排队" in second.json()["detail"] or "执行中" in second.json()["detail"]


def test_failed_job_is_requeued_with_backoff(queued, monkeypatch):
    client, app, settings, batch_id = queued
    client.post(f"/api/v1/batches/{batch_id}/process")

    def boom(*_args, **_kwargs):
        raise RuntimeError("模型网关超时")

    # execute 内部是按模块属性取 process_batch 的，替换模块属性即可生效。
    monkeypatch.setattr(processing, "process_batch", boom)

    worker = JobWorker(app.state.session_factory, settings)
    assert worker.tick() is True

    job = jobs_of(app)[0]
    assert job.status == STATUS_QUEUED, "未到次数上限应回到队列而不是判死"
    assert job.attempts == 1
    assert "超时" in (job.last_error or "")
    # SQLite 读回的 datetime 不带时区，这里统一成 naive 再比，避免 aware/naive 混比。
    assert job.run_after > utcnow().replace(tzinfo=None), "重试要退避，不能立刻再打一次"


def test_job_fails_after_max_attempts(queued, monkeypatch):
    client, app, settings, batch_id = queued
    client.post(f"/api/v1/batches/{batch_id}/process")

    with app.state.session_factory() as session:
        job = session.scalars(select(Job)).first()
        job.max_attempts = 1
        session.commit()

    def boom(*_args, **_kwargs):
        raise RuntimeError("上游持续不可用")

    monkeypatch.setattr(processing, "process_batch", boom)
    JobWorker(app.state.session_factory, settings).tick()

    job = jobs_of(app)[0]
    assert job.status == STATUS_FAILED
    assert job.finished_at is not None


def test_stale_running_job_is_requeued(queued):
    """进程被 kill 后，running 状态的任务不能永久卡住。"""
    client, app, _settings, batch_id = queued
    client.post(f"/api/v1/batches/{batch_id}/process")

    with app.state.session_factory() as session:
        claimed = claim(session, "worker-crashed")
        assert claimed is not None
        job = session.get(Job, claimed.id)
        job.locked_at = utcnow() - timedelta(hours=2)
        session.commit()

    with app.state.session_factory() as session:
        recovered = recover_stale(session, lock_timeout_seconds=600)

    assert recovered == 1
    job = jobs_of(app)[0]
    assert job.status == STATUS_QUEUED
    assert job.worker_id is None
    assert job.locked_at is None


def test_fresh_running_job_is_not_recovered(queued):
    """租约没过期的任务不能被抢走，否则正常执行中的任务会被重复执行。"""
    client, app, _settings, batch_id = queued
    client.post(f"/api/v1/batches/{batch_id}/process")

    with app.state.session_factory() as session:
        claim(session, "worker-alive")

    with app.state.session_factory() as session:
        recovered = recover_stale(session, lock_timeout_seconds=600)

    assert recovered == 0
    assert jobs_of(app)[0].status == STATUS_RUNNING


def test_batch_stuck_in_processing_can_be_restarted(queued):
    """崩溃遗留的 processing 批次，必须能重新发起处理，否则用户会卡死。"""
    client, app, _settings, batch_id = queued
    with app.state.session_factory() as session:
        batch = session.get(Batch, batch_id)
        batch.status = "processing"
        session.commit()

    response = client.post(f"/api/v1/batches/{batch_id}/process")
    assert response.status_code == 202, "没有活跃任务时应该允许重新发起"
    assert jobs_of(app)[0].status == STATUS_QUEUED


def test_jobs_endpoint_lists_workspace_jobs(queued):
    client, _app, _settings, batch_id = queued
    client.post(f"/api/v1/batches/{batch_id}/process")

    response = client.get("/api/v1/jobs")
    assert response.status_code == 200
    items = response.json()
    assert len(items) == 1
    assert items[0]["batch_id"] == batch_id


def test_worker_thread_runs_task_end_to_end(tmp_path: Path):
    """真正启动 worker 线程跑一遍。

    其余用例都是手动调 tick()，这条专门覆盖「应用启动时拉起线程、线程自己
    取任务、跑完回写」这条路径 —— 少了它，线程里的 bug 一个都测不出来。
    """
    settings = Settings(
        app_env="test",
        database_url=f"sqlite:///{tmp_path / 'thread.db'}",
        data_dir=tmp_path / "data",
        weknora_mock_mode=True,
        weknora_default_kb_id="thread-kb",
        bootstrap_email=EMAIL,
        bootstrap_password=PASSWORD,
        job_inline=False,
        job_workers=1,
        job_poll_seconds=0.05,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        client.post("/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD})
        batch_id = client.post(
            "/api/v1/batches",
            json={
                "name": "线程测试",
                "scope_type": "chain",
                "industry_code": "education",
                "chain_code": "basic-content",
                "enterprise_id": "thread-education",
                "purpose": "education_tutoring",
                "attributes": {
                    "province": "江苏",
                    "grade": "初二",
                    "subject": "数学",
                    "publisher": "江苏凤凰教育出版社",
                },
            },
        ).json()["id"]
        client.post(
            f"/api/v1/batches/{batch_id}/assets",
            files=[("files", ("勾股定理.md", DOC.encode("utf-8"), "text/markdown"))],
        )
        client.post(f"/api/v1/batches/{batch_id}/process")

        deadline = time.time() + 20
        detail = {}
        while time.time() < deadline:
            detail = client.get(f"/api/v1/batches/{batch_id}").json()
            if detail["job"]["status"] in {STATUS_SUCCEEDED, STATUS_FAILED}:
                break
            time.sleep(0.05)

    assert detail["job"]["status"] == STATUS_SUCCEEDED, detail["job"].get("last_error")
    assert detail["units"], "线程跑完后应该产出知识单元"
    app.state.engine.dispose()
