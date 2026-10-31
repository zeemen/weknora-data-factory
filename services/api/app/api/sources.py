"""数据源接口：管理周期同步、查看每次同步发生了什么。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.catalog import find_chain, find_enterprise, find_industry, find_purpose
from app.db import get_db
from app.models import Batch, SourceFeed, SourceFile, SyncRun, utcnow
from app.permissions import PERM_BATCH_WRITE
from app.schemas import (
    SourceFeedCreate,
    SourceFeedResponse,
    SourceFeedUpdate,
    SourcePreview,
    SourceSyncResponse,
    SyncRunResponse,
)
from app.services import sources
from app.services.jobs import KIND_SYNC_SOURCE, enqueue, find_active_job, run_inline

from .deps import Principal, get_principal, require_permission

router = APIRouter(tags=["sources"])


def _get_feed_or_404(session: Session, feed_id: str, workspace_id: str) -> SourceFeed:
    feed = session.get(SourceFeed, feed_id)
    if not feed or feed.workspace_id != workspace_id:
        raise HTTPException(status_code=404, detail="数据源不存在")
    return feed


def _resolve_scope(payload: SourceFeedCreate) -> dict:
    """数据源必须带上归属，否则同步进来的资料匹配不到处理模板。"""
    industry = find_industry(payload.industry_code)
    if not industry:
        raise HTTPException(status_code=400, detail="所属行业无效")
    chain = find_chain(payload.industry_code, payload.chain_code)
    if not chain:
        raise HTTPException(status_code=400, detail="产业环节与所属行业不匹配")
    purpose = find_purpose(payload.purpose)
    if not purpose:
        raise HTTPException(status_code=400, detail="资料用途无效")
    return {
        "industry_code": industry["code"],
        "industry_name": industry["name"],
        "chain_code": chain["code"],
        "chain_name": chain["name"],
        "purpose": purpose["code"],
        "template_name": purpose["template_name"],
    }


def feed_response(session: Session, feed: SourceFeed, *, file_count: int | None = None) -> dict:
    if file_count is None:
        file_count = (
            session.scalar(
                select(func.count())
                .select_from(SourceFile)
                .where(SourceFile.feed_id == feed.id, SourceFile.state == "active")
            )
            or 0
        )
    missing = (
        session.scalar(
            select(func.count())
            .select_from(SourceFile)
            .where(SourceFile.feed_id == feed.id, SourceFile.state == "missing")
        )
        or 0
    )
    batch_count = (
        session.scalar(
            select(func.count()).select_from(Batch).where(Batch.source_feed_id == feed.id)
        )
        or 0
    )
    return {
        "id": feed.id,
        "name": feed.name,
        "kind": feed.kind,
        "kind_label": sources.SOURCE_KIND_LABELS.get(feed.kind, feed.kind),
        "location": feed.location,
        "scope_type": feed.scope_type,
        "industry_code": feed.industry_code,
        "industry_name": feed.industry_name,
        "chain_code": feed.chain_code,
        "chain_name": feed.chain_name,
        "enterprise_id": feed.enterprise_id,
        "enterprise_name": feed.enterprise_name,
        "purpose": feed.purpose,
        "template_name": feed.template_name,
        "attributes": feed.attributes or {},
        "interval_hours": feed.interval_hours,
        "enabled": feed.enabled,
        "last_sync_at": feed.last_sync_at,
        "next_sync_at": feed.next_sync_at,
        "last_status": feed.last_status,
        "last_message": feed.last_message,
        "file_count": file_count,
        "missing_count": missing,
        "batch_count": batch_count,
        "created_at": feed.created_at,
    }


def sync_run_response(run: SyncRun, feed_name: str | None = None) -> dict:
    return {
        "id": run.id,
        "feed_id": run.feed_id,
        "feed_name": feed_name,
        "trigger": run.trigger,
        "status": run.status,
        "added": run.added,
        "modified": run.modified,
        "removed": run.removed,
        "unchanged": run.unchanged,
        "skipped": run.skipped,
        "batch_id": run.batch_id,
        "message": run.message,
        "detail": run.detail_json or {},
        "started_at": run.started_at,
        "finished_at": run.finished_at,
    }


@router.get("/sources", response_model=list[SourceFeedResponse])
def list_sources(
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> list[dict]:
    feeds = list(
        session.scalars(
            select(SourceFeed)
            .where(SourceFeed.workspace_id == principal.workspace_id)
            .order_by(SourceFeed.created_at.desc())
        )
    )
    return [feed_response(session, feed) for feed in feeds]


@router.post("/sources", response_model=SourceFeedResponse, status_code=201)
def create_source(
    payload: SourceFeedCreate,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require_permission(PERM_BATCH_WRITE)),
) -> dict:
    scope = _resolve_scope(payload)
    if payload.kind not in sources.SOURCE_KINDS:
        raise HTTPException(status_code=400, detail="数据源类型无效")

    enterprise = find_enterprise(payload.enterprise_id)
    if payload.scope_type == "enterprise" and not enterprise:
        raise HTTPException(status_code=400, detail="企业知识必须关联企业主体")

    feed = SourceFeed(
        workspace_id=principal.workspace_id,
        name=payload.name.strip(),
        kind=payload.kind,
        location=payload.location.strip(),
        scope_type=payload.scope_type,
        enterprise_id=enterprise["id"] if enterprise else None,
        enterprise_name=enterprise["name"] if enterprise else None,
        attributes={
            key: value
            for key, value in payload.attributes.items()
            if value is not None and value != ""
        },
        interval_hours=payload.interval_hours,
        enabled=payload.enabled,
        last_status="idle",
        created_by=principal.user.id,
        **scope,
    )
    # 周期为 0 表示只手动同步，不参与调度。
    feed.next_sync_at = None
    session.add(feed)
    session.commit()
    session.refresh(feed)
    if feed.enabled and feed.interval_hours > 0:
        sources.schedule_next(feed)
        session.commit()
    return feed_response(session, feed)


@router.patch("/sources/{feed_id}", response_model=SourceFeedResponse)
def update_source(
    feed_id: str,
    payload: SourceFeedUpdate,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require_permission(PERM_BATCH_WRITE)),
) -> dict:
    feed = _get_feed_or_404(session, feed_id, principal.workspace_id)
    if payload.name is not None:
        feed.name = payload.name.strip()
    if payload.location is not None:
        feed.location = payload.location.strip()
    if payload.attributes is not None:
        merged = dict(feed.attributes or {})
        merged.update(
            {key: value for key, value in payload.attributes.items() if value not in (None, "")}
        )
        feed.attributes = merged
    if payload.interval_hours is not None:
        feed.interval_hours = payload.interval_hours
    if payload.enabled is not None:
        feed.enabled = payload.enabled
    feed.updated_at = utcnow()
    if feed.enabled and feed.interval_hours > 0:
        if feed.next_sync_at is None or payload.interval_hours is not None:
            sources.schedule_next(feed)
    else:
        feed.next_sync_at = None
    session.commit()
    session.refresh(feed)
    return feed_response(session, feed)


@router.delete("/sources/{feed_id}", status_code=204)
def delete_source(
    feed_id: str,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require_permission(PERM_BATCH_WRITE)),
) -> None:
    """删除数据源只停掉"以后自动同步"，已经同步出来的批次和知识单元都保留。"""
    feed = _get_feed_or_404(session, feed_id, principal.workspace_id)
    # 批次留着但要把来源指针摘掉：PostgreSQL 的外键会挡住删除，
    # 而"这批资料来自某个已删除的数据源"这种悬空引用对谁都没用。
    session.execute(
        update(Batch).where(Batch.source_feed_id == feed.id).values(source_feed_id=None)
    )
    session.execute(delete(SourceFile).where(SourceFile.feed_id == feed.id))
    session.execute(delete(SyncRun).where(SyncRun.feed_id == feed.id))
    session.delete(feed)
    session.commit()


@router.post("/sources/preview", response_model=SourcePreview)
def preview_source(
    payload: SourceFeedCreate,
    request: Request,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require_permission(PERM_BATCH_WRITE)),
) -> dict:
    """正式建之前先试扫一遍：路径写错、清单打不开，现在就该知道。"""
    settings = request.app.state.settings
    probe = SourceFeed(
        id="preview",
        workspace_id=principal.workspace_id,
        name=payload.name,
        kind=payload.kind,
        location=payload.location.strip(),
        interval_hours=payload.interval_hours,
    )
    try:
        scan = sources.scan_feed(probe, settings)
    except sources.SourceError as exc:
        return {"ok": False, "message": str(exc), "files": [], "skipped": [], "total": 0}
    return {
        "ok": True,
        "message": f"可以访问，发现 {len(scan.files)} 份可处理资料。",
        "total": len(scan.files),
        "files": [
            {"path": item.relative_path, "size": item.size_bytes} for item in scan.files[:20]
        ],
        "skipped": scan.skipped[:20],
    }


@router.post("/sources/{feed_id}/sync", response_model=SourceSyncResponse, status_code=202)
def sync_source_now(
    feed_id: str,
    request: Request,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require_permission(PERM_BATCH_WRITE)),
) -> dict:
    feed = _get_feed_or_404(session, feed_id, principal.workspace_id)
    settings = request.app.state.settings
    key = sources.DEDUPE_SYNC.format(feed_id=feed.id)
    if find_active_job(session, kind=KIND_SYNC_SOURCE, dedupe_key=key):
        raise HTTPException(status_code=409, detail="这个数据源正在同步，请稍后查看结果")

    job = enqueue(
        session,
        kind=KIND_SYNC_SOURCE,
        workspace_id=principal.workspace_id,
        payload={"feed_id": feed.id, "trigger": "manual"},
        dedupe_key=key,
        max_attempts=1,
    )
    feed.last_status = "queued"
    feed.updated_at = utcnow()
    session.commit()

    if settings.job_inline:
        run_inline(session, settings, job)
        session.refresh(job)

    return {
        "feed_id": feed.id,
        "job_id": job.id,
        "status": job.status,
        "message": "已开始同步" if not settings.job_inline else "同步已完成",
    }


@router.get("/sources/{feed_id}/runs", response_model=list[SyncRunResponse])
def list_feed_runs(
    feed_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> list[dict]:
    feed = _get_feed_or_404(session, feed_id, principal.workspace_id)
    runs = session.scalars(
        select(SyncRun)
        .where(SyncRun.feed_id == feed.id)
        .order_by(SyncRun.started_at.desc())
        .limit(limit)
    )
    return [sync_run_response(run, feed.name) for run in runs]


@router.get("/sync-runs", response_model=list[SyncRunResponse])
def list_sync_runs(
    limit: int = Query(default=30, ge=1, le=100),
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> list[dict]:
    rows = session.execute(
        select(SyncRun, SourceFeed.name)
        .join(SourceFeed, SyncRun.feed_id == SourceFeed.id)
        .where(SyncRun.workspace_id == principal.workspace_id)
        .order_by(SyncRun.started_at.desc())
        .limit(limit)
    ).all()
    return [sync_run_response(run, name) for run, name in rows]
