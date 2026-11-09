"""jobs.dedupe_key 部分唯一约束：只对活跃任务去重，堵住并发双入队，且不误伤历史任务。"""

from __future__ import annotations

import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Job


def _add_job(engine, *, job_id: str, dedupe_key, status: str) -> None:
    with Session(engine) as session:
        session.add(
            Job(
                id=job_id,
                workspace_id="w1",
                kind="sync_source",
                status=status,
                dedupe_key=dedupe_key,
            )
        )
        session.commit()


def test_active_dedupe_unique_index_created(app) -> None:
    """create_app 启动迁移后，jobs 表必须存在 uq_jobs_active_dedupe 部分唯一索引。"""
    engine = app.state.engine
    indexes = inspect(engine).get_indexes("jobs")
    names = [idx["name"] for idx in indexes]
    assert "uq_jobs_active_dedupe" in names


def test_two_active_jobs_with_same_key_conflict(app) -> None:
    """两条活跃（queued/running）同 dedupe_key 任务必须违反部分唯一约束。"""
    engine = app.state.engine
    _add_job(engine, job_id="j1", dedupe_key="feed-x", status="queued")
    with pytest.raises(IntegrityError):
        _add_job(engine, job_id="j2", dedupe_key="feed-x", status="running")


def test_completed_jobs_with_same_key_allowed(app) -> None:
    """已完成（succeeded）的同 dedupe_key 任务允许并存 —— 多周期同步的历史不冲突。"""
    engine = app.state.engine
    _add_job(engine, job_id="j3", dedupe_key="feed-x", status="succeeded")
    _add_job(engine, job_id="j4", dedupe_key="feed-x", status="succeeded")


def test_null_dedupe_key_not_constrained(app) -> None:
    """无去重键的活跃任务彼此不冲突（部分索引不含 NULL）。"""
    engine = app.state.engine
    _add_job(engine, job_id="j5", dedupe_key=None, status="queued")
    _add_job(engine, job_id="j6", dedupe_key=None, status="queued")
