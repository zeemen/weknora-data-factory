"""后台任务队列。

为什么用数据库当队列而不是 Redis、Celery：

这个产品的部署目标是「单机或小集群，装起来就能用」。多背一个中间件，
用户就得先运维 Redis 才能开始处理第一份资料。任务表加上进程内 worker
已经能覆盖掉真实需求：不阻塞请求、失败可重试、崩溃可恢复、多进程不重复执行。

三条保证：

1. **不重复执行**。抢任务是一条带 `status='queued'` 条件的 UPDATE，
   多进程同时抢也只有一方 rowcount 为 1。
2. **不永久卡住**。worker 挂在 running 状态时，超过 `job_lock_timeout_seconds`
   的任务会被放回队列，进程崩溃不会让批次永远停在「处理中」。
3. **失败有退避**。失败按 5s、10s、20s 退避重试，超过 `max_attempts` 才判死。
"""

from __future__ import annotations

import logging
import os
import socket
import threading
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import Job, utcnow

logger = logging.getLogger(__name__)

KIND_PROCESS_BATCH = "process_batch"
# 周期数据源同步。它的去重键不是批次（那时还没有批次），而是数据源本身。
KIND_SYNC_SOURCE = "sync_source"

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"
STATUS_CANCELED = "canceled"

ACTIVE_STATUSES = (STATUS_QUEUED, STATUS_RUNNING)


class JobFatalError(Exception):
    """重试也不会好的失败，比如批次已经被删掉、任务类型不认识。"""


@dataclass(slots=True)
class ClaimedJob:
    """离开 session 之后还能安全使用的任务快照。

    ORM 对象一旦 session 关闭就是 detached，跨线程传它只会得到
    DetachedInstanceError，所以这里只带走执行需要的字段。
    """

    id: str
    kind: str
    batch_id: str | None
    payload: dict[str, Any] = field(default_factory=dict)
    attempts: int = 1


def batch_dedupe_key(batch_id: str) -> str:
    return f"batch:{batch_id}"


def _dedupe_conditions(
    kind: str,
    batch_id: str | None,
    dedupe_key: str | None,
) -> list[Any]:
    """去重要看"这是同一个东西的第二个任务吗"。

    处理任务按批次去重，同步任务按数据源去重 —— 同步任务发起时批次还没建出来，
    只能靠数据源标识。旧任务没有 dedupe_key 列，所以批次场景同时按 batch_id 兜底。
    """
    conditions: list[Any] = [Job.kind == kind, Job.status.in_(ACTIVE_STATUSES)]
    if dedupe_key:
        conditions.append(Job.dedupe_key == dedupe_key)
    elif batch_id:
        conditions.append(
            (Job.dedupe_key == batch_dedupe_key(batch_id)) | (Job.batch_id == batch_id)
        )
    else:
        conditions.append(Job.batch_id.is_(None))
    return conditions


def find_active_job(
    session: Session,
    *,
    kind: str,
    batch_id: str | None = None,
    dedupe_key: str | None = None,
) -> Job | None:
    """查这个批次（或这个数据源）是否已有排队或执行中的任务。"""
    return session.scalars(
        select(Job).where(*_dedupe_conditions(kind, batch_id, dedupe_key))
    ).first()


def enqueue(
    session: Session,
    *,
    kind: str,
    workspace_id: str,
    batch_id: str | None = None,
    payload: dict[str, Any] | None = None,
    max_attempts: int = 3,
    priority: int = 0,
    dedupe_key: str | None = None,
) -> Job:
    """入队。同一个批次已有排队或执行中的任务时直接复用，不重复排队。

    这个判断是「重复点击开始处理」的防线：用户在界面上多点几次，
    不应该产生几个任务同时重写同一批知识单元。
    """
    existing = session.scalars(
        select(Job).where(*_dedupe_conditions(kind, batch_id, dedupe_key))
    ).first()
    if existing:
        return existing

    job = Job(
        workspace_id=workspace_id,
        batch_id=batch_id,
        kind=kind,
        status=STATUS_QUEUED,
        max_attempts=max_attempts,
        priority=priority,
        dedupe_key=dedupe_key or (batch_dedupe_key(batch_id) if batch_id else None),
        payload_json=payload or {},
    )
    try:
        # 部分唯一索引（uq_jobs_active_dedupe）保证活跃任务不可能重复；这里在 savepoint
        # 内试插，并发竞态下另一条已先行插入时本事务会拿到 IntegrityError，回收成复用它。
        with session.begin_nested():
            session.add(job)
            session.flush()
    except IntegrityError:
        existing = session.scalars(
            select(Job).where(*_dedupe_conditions(kind, batch_id, dedupe_key))
        ).first()
        return existing or job
    return job


def claim(
    session: Session,
    worker_id: str,
    *,
    now=None,
) -> ClaimedJob | None:
    """抢一个到期的任务。抢不到返回 None。"""
    current = now or utcnow()
    candidate = session.scalar(
        select(Job.id)
        .where(Job.status == STATUS_QUEUED, Job.run_after <= current)
        .order_by(Job.priority.desc(), Job.run_after, Job.created_at)
        .limit(1)
    )
    if not candidate:
        return None

    claimed = session.execute(
        update(Job)
        .where(Job.id == candidate, Job.status == STATUS_QUEUED)
        .values(
            status=STATUS_RUNNING,
            worker_id=worker_id,
            locked_at=current,
            started_at=current,
            attempts=Job.attempts + 1,
            stage="starting",
            progress=0,
        )
    )
    if claimed.rowcount != 1:
        # 被别的 worker 抢先了，让调用方下一轮再试。
        session.rollback()
        return None
    session.commit()

    job = session.get(Job, candidate)
    if job is None:
        return None
    return ClaimedJob(
        id=job.id,
        kind=job.kind,
        batch_id=job.batch_id,
        payload=dict(job.payload_json or {}),
        attempts=job.attempts,
    )


def report_progress(
    session: Session,
    job_id: str | None,
    *,
    progress: int,
    stage: str | None = None,
) -> None:
    """上报进度。只 update 不 commit，跟随调用方下一次提交一起落地。"""
    if not job_id:
        return
    values: dict[str, Any] = {"progress": max(0, min(100, progress))}
    if stage:
        values["stage"] = stage
    session.execute(update(Job).where(Job.id == job_id).values(**values))


def mark_succeeded(session: Session, job_id: str) -> None:
    session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(
            status=STATUS_SUCCEEDED,
            progress=100,
            stage="done",
            finished_at=utcnow(),
            worker_id=None,
            locked_at=None,
            last_error=None,
        )
    )
    session.commit()


def mark_failed(
    session: Session,
    job_id: str,
    error: str,
    *,
    backoff_seconds: float = 5.0,
    fatal: bool = False,
) -> Job | None:
    """记录失败。可重试的放回队列，不可重试或超过次数的判死。"""
    job = session.get(Job, job_id)
    if job is None:
        return None

    job.last_error = error[:2000]
    job.worker_id = None
    job.locked_at = None

    exhausted = fatal or job.attempts >= job.max_attempts
    if exhausted:
        job.status = STATUS_FAILED
        job.stage = "failed"
        job.finished_at = utcnow()
    else:
        # 指数退避：第 1 次失败等 5 秒，第 2 次 10 秒，避免上游抖动时疯狂重试。
        delay = backoff_seconds * (2 ** max(0, job.attempts - 1))
        job.status = STATUS_QUEUED
        job.stage = "retrying"
        job.run_after = utcnow() + timedelta(seconds=delay)
    session.commit()
    return job


def recover_stale(session: Session, *, lock_timeout_seconds: int) -> int:
    """把租约过期的 running 任务放回队列。

    进程被 kill、容器被重启之后，任务会停在 running。不回收的话，
    用户会看到一个永远转圈的批次。
    """
    cutoff = utcnow() - timedelta(seconds=lock_timeout_seconds)
    result = session.execute(
        update(Job)
        .where(Job.status == STATUS_RUNNING, Job.locked_at.is_not(None), Job.locked_at < cutoff)
        .values(
            status=STATUS_QUEUED,
            worker_id=None,
            locked_at=None,
            stage="requeued",
            run_after=utcnow(),
            last_error="执行进程失去响应，任务已重新排队",
        )
    )
    session.commit()
    return result.rowcount or 0


def execute(session_factory: sessionmaker[Session], settings: Settings, job: ClaimedJob) -> None:
    """按任务类型分发。新增任务类型在这里加一个分支。"""
    if job.kind == KIND_PROCESS_BATCH:
        if not job.batch_id:
            raise JobFatalError("处理任务缺少批次标识")
        # 延迟导入：processing 反过来依赖 jobs 的进度上报，顶层导入会成环。
        from app.services.processing import process_batch

        process_batch(session_factory, job.batch_id, settings, job_id=job.id)
        return
    if job.kind == KIND_SYNC_SOURCE:
        feed_id = (job.payload or {}).get("feed_id")
        if not feed_id:
            raise JobFatalError("同步任务缺少数据源标识")
        # 延迟导入：sources 反过来依赖这里的入队函数。
        from app.services.sources import run_sync

        run_sync(
            session_factory,
            settings,
            str(feed_id),
            trigger=str((job.payload or {}).get("trigger") or "schedule"),
            job_id=job.id,
        )
        return
    raise JobFatalError(f"未知的任务类型：{job.kind}")


def run_inline(
    session: Session,
    settings: Settings,
    job: Job,
) -> None:
    """同步执行一次，供测试和不启 worker 的脚本使用。

    失败照样记在任务上，但会把异常抛出去 —— 同步调用方需要立刻知道出错，
    静默失败会让测试变成假绿。
    """
    job.status = STATUS_RUNNING
    job.attempts += 1
    job.started_at = utcnow()
    job.stage = "starting"
    job.progress = 0
    session.commit()

    snapshot = ClaimedJob(
        id=job.id,
        kind=job.kind,
        batch_id=job.batch_id,
        payload=dict(job.payload_json or {}),
        attempts=job.attempts,
    )
    try:
        execute(session_factory_of(session), settings, snapshot)
    except Exception as exc:
        session.rollback()
        mark_failed(
            session,
            job.id,
            str(exc),
            backoff_seconds=settings.job_retry_backoff_seconds,
            fatal=isinstance(exc, JobFatalError),
        )
        raise
    mark_succeeded(session, job.id)


def session_factory_of(session: Session) -> sessionmaker[Session]:
    """从已绑定的 session 取出 sessionmaker，供 execute 内部开新会话。

    同步路径下传进来的就是绑好 engine 的 session，用它反查绑定即可，
    不必让每个调用点都额外传一次工厂。
    """
    return sessionmaker(bind=session.get_bind(), expire_on_commit=False)


class JobWorker(threading.Thread):
    """进程内 worker。每个线程一个连接、一个 worker_id，便于排查卡在谁手里。"""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: Settings,
        index: int = 0,
    ) -> None:
        super().__init__(name=f"job-worker-{index}", daemon=True)
        self.session_factory = session_factory
        self.settings = settings
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}:{index}"
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        logger.info("任务 worker 启动：%s", self.worker_id)
        while not self._stop.is_set():
            try:
                busy = self.tick()
            except Exception as exc:  # noqa: BLE001
                # worker 线程不能死：死了就再也没人处理任务了。
                logger.exception("任务 worker 异常：%s", exc)
                self._stop.wait(self.settings.job_poll_seconds)
                continue
            if not busy:
                self._stop.wait(self.settings.job_poll_seconds)
        logger.info("任务 worker 停止：%s", self.worker_id)

    def tick(self) -> bool:
        """处理一个任务。返回 False 表示队列空。"""
        with self.session_factory() as session:
            job = claim(session, self.worker_id)

        if job is None:
            return False

        try:
            execute(self.session_factory, self.settings, job)
        except Exception as exc:  # noqa: BLE001
            logger.warning("任务 %s 执行失败（第 %s 次）：%s", job.id, job.attempts, exc)
            with self.session_factory() as session:
                mark_failed(
                    session,
                    job.id,
                    str(exc),
                    backoff_seconds=self.settings.job_retry_backoff_seconds,
                    fatal=isinstance(exc, JobFatalError),
                )
        else:
            with self.session_factory() as session:
                mark_succeeded(session, job.id)
        return True


def start_workers(
    session_factory: sessionmaker[Session],
    settings: Settings,
) -> list[JobWorker]:
    if settings.job_inline or settings.job_workers <= 0:
        return []

    # 启动时先回收上一次进程留下的僵死任务，否则它们要等一个租期才恢复。
    with session_factory() as session:
        recovered = recover_stale(
            session, lock_timeout_seconds=settings.job_lock_timeout_seconds
        )
    if recovered:
        logger.info("回收了 %s 个租约超时的任务", recovered)

    workers = [
        JobWorker(session_factory, settings, index)
        for index in range(settings.job_workers)
    ]
    for worker in workers:
        worker.start()
    return workers


def stop_workers(workers: list[JobWorker]) -> None:
    for worker in workers:
        worker.stop()
    for worker in workers:
        worker.join(timeout=5)
