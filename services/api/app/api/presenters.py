from __future__ import annotations

from collections.abc import Iterable

from app.models import (
    Batch,
    Delivery,
    Job,
    KnowledgeRelation,
    KnowledgeUnit,
    QualityIssue,
    SourceAsset,
)


def job_response(job: Job) -> dict:
    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "stage": job.stage,
        "progress": job.progress,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "last_error": job.last_error,
        "batch_id": job.batch_id,
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
    }


def batch_summary(
    batch: Batch,
    created_by_name: str | None = None,
    source_feed_name: str | None = None,
) -> dict:
    return {
        "id": batch.id,
        "name": batch.name,
        "scope_type": batch.scope_type,
        "industry_code": batch.industry_code,
        "industry_name": batch.industry_name,
        "chain_code": batch.chain_code,
        "chain_name": batch.chain_name,
        "enterprise_id": batch.enterprise_id,
        "enterprise_name": batch.enterprise_name,
        "purpose": batch.purpose,
        "template_name": batch.template_name,
        "attributes": batch.attributes or {},
        "status": batch.status,
        "engine": batch.engine or "rules",
        "engine_model": batch.engine_model,
        "engine_note": batch.engine_note,
        "total_assets": batch.total_assets,
        "total_units": batch.total_units,
        # 段落级增量：没有这两列之前，改一个错别字会把整份资料重新抽取一遍。
        "reused_units": batch.reused_units or 0,
        "stale_units": batch.stale_units or 0,
        "total_issues": batch.total_issues,
        "open_issues": batch.open_issues,
        "error_message": batch.error_message,
        "created_by_name": created_by_name,
        "source_feed_id": batch.source_feed_id,
        "source_feed_name": source_feed_name,
        "created_at": batch.created_at,
        "updated_at": batch.updated_at,
    }


def asset_response(asset: SourceAsset) -> dict:
    return {
        "id": asset.id,
        "filename": asset.filename,
        "mime_type": asset.mime_type,
        "size_bytes": asset.size_bytes,
        "sha256": asset.sha256,
        "status": asset.status,
        "unit_count": asset.unit_count,
        "error_message": asset.error_message,
        "created_at": asset.created_at,
    }


def unit_response(unit: KnowledgeUnit, asset_name: str | None = None) -> dict:
    return {
        "id": unit.id,
        "asset_id": unit.asset_id,
        "asset_name": asset_name,
        "unit_type": unit.unit_type,
        "title": unit.title,
        "content": unit.content,
        "metadata_json": unit.metadata_json or {},
        "source_locator": unit.source_locator,
        "confidence": unit.confidence,
        "status": unit.status,
        "created_at": unit.created_at,
    }


def issue_response(issue: QualityIssue, resolved_by_name: str | None = None) -> dict:
    return {
        "id": issue.id,
        "batch_id": issue.batch_id,
        "asset_id": issue.asset_id,
        "unit_id": issue.unit_id,
        "severity": issue.severity,
        "code": issue.code,
        "title": issue.title,
        "detail": issue.detail,
        "suggestion": issue.suggestion,
        "status": issue.status,
        "resolved_by_name": resolved_by_name,
        "resolved_at": issue.resolved_at,
        "created_at": issue.created_at,
    }


def relation_response(
    relation: KnowledgeRelation, source_title: str | None, target_title: str | None
) -> dict:
    return {
        "id": relation.id,
        "source_unit_id": relation.source_unit_id,
        "target_unit_id": relation.target_unit_id,
        "source_title": source_title,
        "target_title": target_title,
        "relation_type": relation.relation_type,
        "label": relation.label,
        "evidence_source": relation.evidence_source,
        "evidence_target": relation.evidence_target,
        "confidence": relation.confidence,
        "status": relation.status,
        "created_at": relation.created_at,
    }


def delivery_response(
    delivery: Delivery,
    batch_name: str | None = None,
    created_by_name: str | None = None,
    revoked_by_name: str | None = None,
) -> dict:
    return {
        "id": delivery.id,
        "batch_id": delivery.batch_id,
        "batch_name": batch_name,
        "target_kb_id": delivery.target_kb_id,
        "target_kb_name": delivery.target_kb_name,
        "mode": delivery.mode,
        "status": delivery.status,
        "message": delivery.message,
        "external_ids": delivery.external_ids or [],
        "delivered_entries": delivery.delivered_entries or 0,
        "created_by_name": created_by_name,
        "revoked_at": delivery.revoked_at,
        "revoked_by_name": revoked_by_name,
        "revoke_message": delivery.revoke_message,
        "created_at": delivery.created_at,
    }


def unique_by_id(items: Iterable) -> list:
    seen: set[str] = set()
    result = []
    for item in items:
        if item.id in seen:
            continue
        seen.add(item.id)
        result.append(item)
    return result
