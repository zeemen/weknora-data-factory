from __future__ import annotations

import hashlib
import uuid
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app.catalog import (
    find_chain,
    find_enterprise,
    find_industry,
    find_purpose,
)
from app.db import get_db
from app.integrations.weknora import DeliveryDocument, DeliveryPayload, WeKnoraAdapter
from app.models import (
    Batch,
    Delivery,
    Job,
    KnowledgeRelation,
    KnowledgeUnit,
    QualityIssue,
    SourceAsset,
    SourceFeed,
    User,
    utcnow,
)
from app.permissions import PERM_BATCH_WRITE, PERM_DELIVER, PERM_REVIEW
from app.schemas import (
    BatchAttributesUpdate,
    BatchCreate,
    BatchDetail,
    BatchSummary,
    DeliveryCreate,
    DeliveryResponse,
    DeliveryRevoke,
    IssueResponse,
    IssueUpdate,
    JobResponse,
    ProcessResponse,
    RelationResponse,
    RelationUpdate,
    UnitListResponse,
    UploadResult,
)
from app.services.delivery_templates import render_k3_document
from app.services.extraction import (
    AUDIO_EXTENSIONS,
    IMAGE_EXTENSIONS,
    SUPPORTED_TEXT_EXTENSIONS,
    UNSUPPORTED_PROCESSABLE_EXTENSIONS,
    VIDEO_EXTENSIONS,
)
from app.services.jobs import (
    KIND_PROCESS_BATCH,
    enqueue,
    find_active_job,
    run_inline,
)

from .deps import Principal, get_principal, require_permission
from .presenters import (
    asset_response,
    batch_summary,
    delivery_response,
    issue_response,
    job_response,
    relation_response,
    unit_response,
)

router = APIRouter(tags=["batches"])

# 图片和音视频都允许上传：能处理的直接处理，不能处理的会进入质量队列让人看见，
# 而不是在上传时被静默拒绝 —— 用户需要知道「这份资料我收到了，但还需要你处理」。
ALLOWED_EXTENSIONS = (
    SUPPORTED_TEXT_EXTENSIONS
    | IMAGE_EXTENSIONS
    | AUDIO_EXTENSIONS
    | VIDEO_EXTENSIONS
    | UNSUPPORTED_PROCESSABLE_EXTENSIONS
)
MAX_FILES_PER_REQUEST = 20


def _get_batch_or_404(session: Session, batch_id: str, workspace_id: str) -> Batch:
    """跨工作区的批次一律按“不存在”处理，不泄露其他租户的数据是否存在。"""
    batch = session.get(Batch, batch_id)
    if not batch or batch.workspace_id != workspace_id:
        raise HTTPException(status_code=404, detail="处理批次不存在")
    return batch


def _sort_units(units: list[KnowledgeUnit], assets: list[SourceAsset]) -> list[KnowledgeUnit]:
    """按「来源文件上传顺序 → 文件内片段顺序」排列，保证每次打开看到同样的阅读顺序。"""
    asset_rank = {asset.id: index for index, asset in enumerate(assets)}
    return sorted(units, key=lambda unit: (asset_rank.get(unit.asset_id, 0), unit.position))


def _get_batch_detail(session: Session, batch: Batch) -> dict:
    assets = list(
        session.scalars(
            select(SourceAsset)
            .where(SourceAsset.batch_id == batch.id)
            .order_by(SourceAsset.created_at)
        )
    )
    units = _sort_units(
        list(session.scalars(select(KnowledgeUnit).where(KnowledgeUnit.batch_id == batch.id))),
        assets,
    )
    issues = list(
        session.scalars(
            select(QualityIssue)
            .where(QualityIssue.batch_id == batch.id)
            .order_by(QualityIssue.created_at)
        )
    )
    relations = list(
        session.scalars(
            select(KnowledgeRelation)
            .where(KnowledgeRelation.batch_id == batch.id)
            .order_by(KnowledgeRelation.created_at)
        )
    )
    deliveries = list(
        session.scalars(
            select(Delivery)
            .where(Delivery.batch_id == batch.id)
            .order_by(Delivery.created_at.desc())
        )
    )

    # 只展示这个批次最近一次任务，历史重跑记录不占界面。
    job = session.scalars(
        select(Job).where(Job.batch_id == batch.id).order_by(Job.created_at.desc()).limit(1)
    ).first()

    asset_names = {asset.id: asset.filename for asset in assets}
    unit_titles = {unit.id: unit.title for unit in units}
    # 增量批次的关系可能指向复用的旧片段（它们在更早的批次里），标题要按 ID 补齐，
    # 否则关系卡片会显示两个空白端点，人看不出这条关系连的是谁。
    missing_titles = {
        unit_id
        for relation in relations
        for unit_id in (relation.source_unit_id, relation.target_unit_id)
        if unit_id not in unit_titles
    }
    if missing_titles:
        unit_titles.update(
            dict(
                session.execute(
                    select(KnowledgeUnit.id, KnowledgeUnit.title).where(
                        KnowledgeUnit.id.in_(missing_titles)
                    )
                ).all()
            )
        )
    severity_order = {"error": 0, "warning": 1, "info": 2}
    issues.sort(key=lambda item: (item.status != "open", severity_order.get(item.severity, 3)))

    # 审计痕迹要显示“谁做的”，这里一次性把涉及的用户名取出来，避免逐条查询。
    actor_ids = {batch.created_by, *(issue.resolved_by for issue in issues)}
    actor_ids |= {delivery.created_by for delivery in deliveries}
    actor_ids |= {delivery.revoked_by for delivery in deliveries}
    actor_ids.discard(None)
    actor_names: dict[str, str] = {}
    if actor_ids:
        actor_names = dict(
            session.execute(select(User.id, User.name).where(User.id.in_(actor_ids))).all()
        )

    feed_name = None
    if batch.source_feed_id:
        feed_name = session.scalar(
            select(SourceFeed.name).where(SourceFeed.id == batch.source_feed_id)
        )

    return {
        **batch_summary(
            batch, actor_names.get(batch.created_by or ""), feed_name
        ),
        "assets": [asset_response(asset) for asset in assets],
        "units": [unit_response(unit, asset_names.get(unit.asset_id)) for unit in units],
        "issues": [
            issue_response(issue, actor_names.get(issue.resolved_by or "")) for issue in issues
        ],
        "relations": [
            relation_response(
                relation,
                unit_titles.get(relation.source_unit_id),
                unit_titles.get(relation.target_unit_id),
            )
            for relation in relations
        ],
        "deliveries": [
            delivery_response(
                delivery,
                batch.name,
                actor_names.get(delivery.created_by or ""),
                actor_names.get(delivery.revoked_by or ""),
            )
            for delivery in deliveries
        ],
        "job": job_response(job) if job else None,
    }


@router.get("/batches", response_model=list[BatchSummary])
def list_batches(
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> list[dict]:
    statement = (
        select(Batch)
        .where(Batch.workspace_id == principal.workspace_id)
        .order_by(Batch.created_at.desc())
        .limit(limit)
    )
    if status:
        statement = statement.where(Batch.status == status)
    return [batch_summary(batch) for batch in session.scalars(statement)]


@router.post("/batches", response_model=BatchSummary, status_code=201)
def create_batch(
    payload: BatchCreate,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require_permission(PERM_BATCH_WRITE)),
) -> dict:
    industry = find_industry(payload.industry_code)
    if not industry:
        raise HTTPException(status_code=400, detail="所属行业无效")

    chain = find_chain(payload.industry_code, payload.chain_code)
    if not chain:
        raise HTTPException(status_code=400, detail="产业环节与所属行业不匹配")

    purpose = find_purpose(payload.purpose)
    if not purpose:
        raise HTTPException(status_code=400, detail="资料用途无效")

    enterprise = find_enterprise(payload.enterprise_id)
    if payload.scope_type == "enterprise" and not enterprise:
        raise HTTPException(status_code=400, detail="企业知识必须关联企业主体")
    if enterprise and enterprise["industry"] != payload.industry_code and payload.industry_code != "other":
        raise HTTPException(status_code=400, detail="企业主体与所属行业不匹配")

    attributes = {
        key: value for key, value in payload.attributes.items() if value is not None and value != ""
    }
    now = datetime.now(UTC)
    name = payload.name or f"{industry['name']} · {purpose['name']} · {now:%m月%d日}"
    batch = Batch(
        name=name,
        workspace_id=principal.workspace_id,
        created_by=principal.user.id,
        scope_type=payload.scope_type,
        industry_code=industry["code"],
        industry_name=industry["name"],
        chain_code=chain["code"],
        chain_name=chain["name"],
        enterprise_id=enterprise["id"] if enterprise else None,
        enterprise_name=enterprise["name"] if enterprise else None,
        purpose=purpose["code"],
        template_name=purpose["template_name"],
        attributes=attributes,
        status="draft",
    )
    session.add(batch)
    session.commit()
    session.refresh(batch)
    return batch_summary(batch)


@router.get("/batches/{batch_id}", response_model=BatchDetail)
def get_batch(
    batch_id: str,
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> dict:
    return _get_batch_detail(
        session, _get_batch_or_404(session, batch_id, principal.workspace_id)
    )


@router.patch("/batches/{batch_id}/attributes", response_model=BatchSummary)
def update_batch_attributes(
    batch_id: str,
    payload: BatchAttributesUpdate,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require_permission(PERM_BATCH_WRITE)),
) -> dict:
    batch = _get_batch_or_404(session, batch_id, principal.workspace_id)
    attributes = dict(batch.attributes or {})
    attributes.update(
        {key: value for key, value in payload.attributes.items() if value is not None and value != ""}
    )
    batch.attributes = attributes
    batch.updated_at = utcnow()
    session.commit()
    session.refresh(batch)
    return batch_summary(batch)


@router.post("/batches/{batch_id}/assets", response_model=UploadResult)
async def upload_assets(
    batch_id: str,
    request: Request,
    files: list[UploadFile] = File(...),
    session: Session = Depends(get_db),
    principal: Principal = Depends(require_permission(PERM_BATCH_WRITE)),
) -> dict:
    batch = _get_batch_or_404(session, batch_id, principal.workspace_id)
    if batch.status in {"processing", "delivering"}:
        raise HTTPException(status_code=409, detail="批次正在处理或交付中，暂时不能添加资料")
    if not files:
        raise HTTPException(status_code=400, detail="请选择至少一份资料")
    if len(files) > MAX_FILES_PER_REQUEST:
        raise HTTPException(status_code=400, detail=f"单次最多上传 {MAX_FILES_PER_REQUEST} 份资料")

    settings = request.app.state.settings
    max_bytes = settings.max_upload_mb * 1024 * 1024
    accepted: list[SourceAsset] = []
    duplicates: list[str] = []
    saved_paths: list[Path] = []
    batch_dir = settings.upload_dir / batch.id
    batch_dir.mkdir(parents=True, exist_ok=True)

    try:
        for upload in files:
            filename = Path(upload.filename or "未命名文件").name
            suffix = Path(filename).suffix.lower()
            if suffix not in ALLOWED_EXTENSIONS:
                raise HTTPException(status_code=400, detail=f"不支持的文件格式：{suffix or filename}")
            stored_name = f"{uuid.uuid4().hex}{suffix}"
            target = batch_dir / stored_name
            digest = hashlib.sha256()
            size = 0
            with target.open("wb") as handle:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk)
                    if size > max_bytes:
                        raise HTTPException(
                            status_code=400,
                            detail=f"{filename} 超过单文件 {settings.max_upload_mb}MB 限制",
                        )
                    digest.update(chunk)
                    handle.write(chunk)
            saved_paths.append(target)
            if size == 0:
                raise HTTPException(status_code=400, detail=f"{filename} 是空文件")
            content_hash = digest.hexdigest()
            existing = session.scalar(
                select(SourceAsset).where(
                    SourceAsset.batch_id == batch.id, SourceAsset.sha256 == content_hash
                )
            )
            if existing:
                duplicates.append(filename)
                target.unlink(missing_ok=True)
                saved_paths.remove(target)
                continue
            asset = SourceAsset(
                batch_id=batch.id,
                filename=filename,
                stored_path=str(target),
                mime_type=upload.content_type,
                size_bytes=size,
                sha256=content_hash,
                status="uploaded",
            )
            session.add(asset)
            session.flush()
            accepted.append(asset)
        session.flush()
        batch.total_assets = (
            session.scalar(
                select(func.count()).select_from(SourceAsset).where(SourceAsset.batch_id == batch.id)
            )
            or 0
        )
        if accepted:
            batch.status = "draft"
            batch.error_message = None
        batch.updated_at = utcnow()
        session.commit()
        for asset in accepted:
            session.refresh(asset)
    except HTTPException:
        session.rollback()
        for path in saved_paths:
            path.unlink(missing_ok=True)
        raise
    except Exception:
        session.rollback()
        for path in saved_paths:
            path.unlink(missing_ok=True)
        raise

    return {
        "accepted": [asset_response(asset) for asset in accepted],
        "duplicates": duplicates,
    }


@router.post("/batches/{batch_id}/process", response_model=ProcessResponse, status_code=202)
def start_processing(
    batch_id: str,
    request: Request,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require_permission(PERM_BATCH_WRITE)),
) -> dict:
    batch = _get_batch_or_404(session, batch_id, principal.workspace_id)
    asset_count = session.scalar(
        select(func.count()).select_from(SourceAsset).where(SourceAsset.batch_id == batch.id)
    )
    if not asset_count:
        raise HTTPException(status_code=400, detail="请先添加资料")
    if batch.status == "delivering":
        raise HTTPException(status_code=409, detail="批次正在交付中，请稍后再试")

    # 判断依据是「有没有活跃任务」而不是「批次状态」：进程被 kill 过之后
    # 批次会停在 processing 但没有任务在跑，那种情况必须允许重新发起。
    if find_active_job(session, kind=KIND_PROCESS_BATCH, batch_id=batch.id):
        raise HTTPException(
            status_code=409, detail="这个批次已有处理任务在排队或执行中，请稍后查看进度"
        )

    settings = request.app.state.settings
    job = enqueue(
        session,
        kind=KIND_PROCESS_BATCH,
        workspace_id=principal.workspace_id,
        batch_id=batch.id,
        max_attempts=settings.job_max_attempts,
    )
    batch.status = "processing"
    batch.error_message = None
    batch.updated_at = utcnow()
    session.commit()

    # 同步模式：请求内跑完，行为与改造前一致（测试和小脚本用）。
    if settings.job_inline:
        run_inline(session, settings, job)
        session.refresh(job)

    return {
        "batch_id": batch.id,
        "status": "processing",
        "message": "AI 处理任务已开始" if not settings.job_inline else "AI 处理已完成",
        "job_id": job.id,
        "job_status": job.status,
        "inline": settings.job_inline,
    }


@router.get("/jobs", response_model=list[JobResponse])
def list_jobs(
    status: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> list[dict]:
    """当前工作区的处理任务，按创建时间倒序。"""
    statement = select(Job).where(Job.workspace_id == principal.workspace_id)
    if status:
        statement = statement.where(Job.status == status)
    statement = statement.order_by(Job.created_at.desc()).limit(limit)
    return [job_response(job) for job in session.scalars(statement)]


@router.patch("/issues/{issue_id}", response_model=IssueResponse)
def update_issue(
    issue_id: str,
    payload: IssueUpdate,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require_permission(PERM_REVIEW)),
) -> dict:
    issue = session.get(QualityIssue, issue_id)
    if not issue:
        raise HTTPException(status_code=404, detail="质量问题不存在")
    batch = _get_batch_or_404(session, issue.batch_id, principal.workspace_id)
    issue.status = payload.status
    if payload.status == "open":
        issue.resolved_by = None
        issue.resolved_at = None
    else:
        issue.resolved_by = principal.user.id
        issue.resolved_at = utcnow()
    session.flush()
    batch.open_issues = (
        session.scalar(
            select(func.count())
            .select_from(QualityIssue)
            .where(QualityIssue.batch_id == batch.id, QualityIssue.status == "open")
        )
        or 0
    )
    if batch.status in {"pending_review", "ready"}:
        batch.status = "pending_review" if batch.open_issues else "ready"
    batch.updated_at = utcnow()
    session.commit()
    session.refresh(issue)
    return issue_response(issue, principal.user.name if issue.resolved_by else None)


@router.patch("/relations/{relation_id}", response_model=RelationResponse)
def update_relation(
    relation_id: str,
    payload: RelationUpdate,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require_permission(PERM_REVIEW)),
) -> dict:
    relation = session.get(KnowledgeRelation, relation_id)
    if not relation:
        raise HTTPException(status_code=404, detail="知识关系不存在")
    _get_batch_or_404(session, relation.batch_id, principal.workspace_id)
    relation.status = payload.status
    session.commit()
    unit_titles = {
        unit.id: unit.title
        for unit in session.scalars(
            select(KnowledgeUnit).where(
                KnowledgeUnit.id.in_([relation.source_unit_id, relation.target_unit_id])
            )
        )
    }
    return relation_response(
        relation,
        unit_titles.get(relation.source_unit_id),
        unit_titles.get(relation.target_unit_id),
    )


def _delivery_content(batch: Batch, units: list[KnowledgeUnit]) -> str:
    lines = [
        f"# {batch.name}",
        "",
        f"知识归属：{batch.scope_type}",
        f"行业：{batch.industry_name} / {batch.chain_name}",
        f"处理模板：{batch.template_name}",
        "",
    ]
    for unit in units:
        lines.extend(
            [
                f"## {unit.title}",
                "",
                unit.content,
                "",
                f"> 来源：{unit.source_locator}",
                "",
            ]
        )
    return "\n".join(lines)


def _aggregate_unit_metadata(units: list[KnowledgeUnit]) -> dict:
    """把若干单元的模型推断属性/主题/实体聚合成文档级元数据。

    模型读出的分类（``detected_attributes_llm``）只作建议，但交付时一并上送，
    Agent 侧才能按学科/年级/教材版本等做检索过滤；这里只聚合、不改写任何单元。
    """
    attr_votes: dict[str, Counter] = {}
    topics: list[str] = []
    entities: dict[str, str] = {}
    for unit in units:
        meta = unit.metadata_json or {}
        detected = meta.get("detected_attributes_llm")
        if isinstance(detected, dict):
            for key, value in detected.items():
                if value in (None, "", "未确定"):
                    continue
                attr_votes.setdefault(key, Counter())[value] += 1
        for topic in meta.get("topics", []) or []:
            if isinstance(topic, str) and topic not in topics:
                topics.append(topic)
        ent = meta.get("entities")
        if isinstance(ent, dict):
            for name, etype in ent.items():
                if isinstance(name, str) and name not in entities:
                    entities[name] = etype if isinstance(etype, str) else "entity"
    attributes = {key: vote.most_common(1)[0][0] for key, vote in attr_votes.items()}
    return {"attributes": attributes, "topics": topics[:12], "entities": entities}


@router.post("/batches/{batch_id}/deliveries", response_model=DeliveryResponse, status_code=201)
async def create_delivery(
    batch_id: str,
    payload: DeliveryCreate,
    request: Request,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require_permission(PERM_DELIVER)),
) -> dict:
    batch = _get_batch_or_404(session, batch_id, principal.workspace_id)
    if batch.status in {"processing", "delivering"}:
        raise HTTPException(status_code=409, detail="批次仍在处理，暂时不能导入")
    if batch.open_issues:
        raise HTTPException(status_code=409, detail="请先处理待确认问题，再导入知识库")

    units = list(
        session.scalars(
            select(KnowledgeUnit)
            .where(
                KnowledgeUnit.batch_id == batch.id,
                # 已被后续版本取代的旧片段不能导进去：
                # 更新之后 Agent 检索到两份互相矛盾的答案，比没有答案更糟。
                KnowledgeUnit.status != "superseded",
            )
            .order_by(KnowledgeUnit.position)
        )
    )
    if not units:
        raise HTTPException(
            status_code=409,
            detail=(
                "这个批次的片段都已被后续更新取代，没有可导入的内容。"
                if batch.total_units
                else "当前批次没有可交付的知识内容"
            ),
        )

    settings = request.app.state.settings
    adapter = WeKnoraAdapter(settings)
    kb_id = payload.kb_id or settings.weknora_default_kb_id
    if not kb_id:
        raise HTTPException(status_code=400, detail="请选择或配置目标 WeKnora 知识库")
    kb_name = payload.kb_name or "WeKnora 知识库"

    assets = {
        asset.id: asset
        for asset in session.scalars(
            select(SourceAsset).where(SourceAsset.batch_id == batch.id)
        )
    }
    # doc_specs 同时记住「这份文档覆盖了哪些单元」，交付后要把外部 ID 写回每个单元，
    # 实现单元级映射（哪条知识对应 WeKnora 里哪份条目）。
    doc_specs: list[dict] = []
    for asset_id, asset in assets.items():
        asset_units = [unit for unit in units if unit.asset_id == asset_id]
        if not asset_units:
            continue
        unit_meta = _aggregate_unit_metadata(asset_units)
        base_metadata = {
            "scope_type": batch.scope_type,
            "industry_code": batch.industry_code,
            "chain_code": batch.chain_code,
            "enterprise_id": batch.enterprise_id,
            "purpose": batch.purpose,
            "unit_count": len(asset_units),
            "source_locators": [u.source_locator for u in asset_units],
            "units": [
                {
                    "id": u.id,
                    "title": u.title,
                    "unit_type": u.unit_type,
                    "confidence": u.confidence,
                    "source_locator": u.source_locator,
                }
                for u in asset_units
            ],
            **batch.attributes,
            **unit_meta,
        }
        # 下游 Agent 有自己的语料规范时按模板重组；识别不了结构时 render 返回 None，
        # 静默退回通用文档（不报错、不改写正文），配置写错也不会把交付打断。
        rendered = (
            render_k3_document(asset_units)
            if settings.delivery_template == "lban_k3"
            else None
        )
        if rendered is not None:
            document = DeliveryDocument(
                title=rendered.title,
                content=rendered.content,
                metadata={**base_metadata, **rendered.metadata},
            )
        else:
            document = DeliveryDocument(
                title=f"{batch.name} · {asset.filename}",
                content=_delivery_content(batch, asset_units),
                metadata=base_metadata,
            )
        doc_specs.append({"asset": asset, "units": asset_units, "document": document})
    documents = [spec["document"] for spec in doc_specs]
    if not documents:
        raise HTTPException(status_code=409, detail="当前批次没有可交付的资料")

    delivery = Delivery(
        batch_id=batch.id,
        target_kb_id=kb_id,
        target_kb_name=kb_name,
        mode="mock" if adapter.should_mock else "live",
        status="processing",
        created_by=principal.user.id,
    )
    batch.status = "delivering"
    batch.updated_at = utcnow()
    session.add(delivery)
    session.commit()
    session.refresh(delivery)

    try:
        outcome = await adapter.deliver(
            DeliveryPayload(knowledge_base_id=kb_id, documents=documents)
        )
        delivery.mode = outcome.mode
        delivery.status = outcome.status
        delivery.message = outcome.message
        delivery.external_ids = outcome.external_ids
        delivery.delivered_entries = len(documents)
        # 单元级映射：每个文档（按资产聚合）的 knowledge_id 写回覆盖的所有单元。
        for index, spec in enumerate(doc_specs):
            knowledge_id = (
                outcome.external_ids[index] if index < len(outcome.external_ids) else None
            )
            if not knowledge_id:
                continue
            for unit in spec["units"]:
                unit.weknora_knowledge_id = knowledge_id
        batch.status = "delivered" if outcome.status == "completed" else "ready"
    except Exception as exc:  # noqa: BLE001
        delivery.status = "failed"
        delivery.message = f"导入异常：{exc}"
        batch.status = "ready"
    batch.updated_at = utcnow()
    session.commit()
    session.refresh(delivery)
    return delivery_response(delivery, batch.name, principal.user.name)


@router.post("/deliveries/{delivery_id}/revoke", response_model=DeliveryResponse)
async def revoke_delivery(
    delivery_id: str,
    payload: DeliveryRevoke,
    request: Request,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require_permission(PERM_DELIVER)),
) -> dict:
    """把一次导入从目标知识库撤回。

    为什么这件事必须做：改完正文重新导入之后，旧版本还留在知识库里，
    Agent 检索到的是两份互相矛盾的答案。交付一旦可逆，才谈得上"更新"。

    撤销失败不做任何美化：状态、消息原样返回，delivery 记录保持"已完成"，
    界面会显示失败原因，人可以去 WeKnora 侧人工处理。
    """
    delivery = session.get(Delivery, delivery_id)
    if delivery is None or delivery.batch_id is None:
        raise HTTPException(status_code=404, detail="交付记录不存在")
    batch = _get_batch_or_404(session, delivery.batch_id, principal.workspace_id)
    if delivery.revoked_at is not None:
        raise HTTPException(status_code=409, detail="这次交付已经撤销过了")
    if delivery.status != "completed":
        raise HTTPException(status_code=409, detail="只有已完成的交付才能撤销")

    settings = request.app.state.settings
    adapter = WeKnoraAdapter(settings)
    try:
        outcome = await adapter.revoke(
            knowledge_base_id=delivery.target_kb_id,
            external_ids=list(delivery.external_ids or []),
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"撤销请求失败：{exc}") from exc

    if outcome.status != "completed":
        # 目标库里可能已经删了一半。如实记录，不写 revoked_at。
        delivery.revoke_message = outcome.message
        batch.updated_at = utcnow()
        session.commit()
        raise HTTPException(status_code=502, detail=outcome.message)

    delivery.revoked_at = utcnow()
    delivery.revoked_by = principal.user.id
    delivery.revoke_message = outcome.message + (f"（{payload.reason}）" if payload.reason else "")
    # 批次回到"可交付"：内容还在，只是目标库里没有了，人可以改完再导一次。
    if batch.status == "delivered":
        batch.status = "ready"
    batch.updated_at = utcnow()
    session.commit()
    session.refresh(delivery)
    return delivery_response(delivery, batch.name, delivery_actor_name(session, delivery), principal.user.name)


def delivery_actor_name(session: Session, delivery: Delivery) -> str | None:
    if not delivery.created_by:
        return None
    return session.scalar(select(User.name).where(User.id == delivery.created_by))


@router.get("/deliveries", response_model=list[DeliveryResponse])
def list_deliveries(
    limit: int = Query(default=50, ge=1, le=100),
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> list[dict]:
    creator = aliased(User)
    revoker = aliased(User)
    rows = session.execute(
        select(Delivery, Batch.name, creator.name, revoker.name)
        .join(Batch, Delivery.batch_id == Batch.id)
        .outerjoin(creator, creator.id == Delivery.created_by)
        .outerjoin(revoker, revoker.id == Delivery.revoked_by)
        .where(Batch.workspace_id == principal.workspace_id)
        .order_by(Delivery.created_at.desc())
        .limit(limit)
    ).all()
    return [
        delivery_response(delivery, batch_name, creator_name, revoker_name)
        for delivery, batch_name, creator_name, revoker_name in rows
    ]


@router.get("/units", response_model=UnitListResponse)
def list_units(
    q: str | None = Query(default=None, max_length=100),
    scope_type: str | None = None,
    industry_code: str | None = None,
    limit: int = Query(default=100, ge=1, le=200),
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> dict:
    filters = [Batch.workspace_id == principal.workspace_id]
    if q:
        filters.append(
            KnowledgeUnit.title.contains(q) | KnowledgeUnit.content.contains(q)
        )
    if scope_type:
        filters.append(Batch.scope_type == scope_type)
    if industry_code:
        filters.append(Batch.industry_code == industry_code)

    base = (
        select(KnowledgeUnit, SourceAsset.filename)
        .join(SourceAsset, KnowledgeUnit.asset_id == SourceAsset.id)
        .join(Batch, KnowledgeUnit.batch_id == Batch.id)
        .where(*filters)
        # 新批次在前，批次内部按「文件上传顺序 → 文件内片段顺序」，读起来才是原文顺序。
        .order_by(
            Batch.created_at.desc(),
            SourceAsset.created_at,
            KnowledgeUnit.position,
        )
    )
    rows = session.execute(base.limit(limit)).all()
    total = session.scalar(
        select(func.count())
        .select_from(KnowledgeUnit)
        .join(Batch, KnowledgeUnit.batch_id == Batch.id)
        .where(*filters)
    ) or 0
    return {
        "items": [unit_response(unit, filename) for unit, filename in rows],
        "total": total,
    }
