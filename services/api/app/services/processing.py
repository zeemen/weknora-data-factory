from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.catalog import ATTRIBUTE_FIELDS, REQUIRED_ATTRIBUTE_LABELS
from app.config import Settings, get_settings
from app.integrations.llm import build_client
from app.models import Batch, KnowledgeRelation, KnowledgeUnit, QualityIssue, SourceAsset, utcnow
from app.services.classification import (
    detect_attributes,
    detect_topics,
    infer_unit_type,
)
from app.services.enrichment import RelationDraft, enrich_units, suggest_relations
from app.services.extraction import (
    EmptyDocumentError,
    ExtractedSection,
    UnsupportedFileError,
    extract_sections,
)

MAX_UNITS_PER_ASSET = 80
CHUNK_TARGET_CHARS = 900
# 无标题的散段：低于该长度基本是页码、页眉页脚或解析残留。
CHUNK_MIN_CHARS = 60
# 有标题的片段：去掉标题后正文低于该长度，说明标题下面其实没有内容。
SHORT_BODY_MIN_CHARS = 24

HEADING_PATTERN = re.compile(r"^\s{0,3}#{1,6}\s+\S")

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ProcessingResult:
    units: int
    issues: int


def _split_on_headings(text: str) -> list[str]:
    blocks: list[str] = []
    current: list[str] = []
    for line in text.splitlines():
        if HEADING_PATTERN.match(line) and any(
            item.strip() and not HEADING_PATTERN.match(item) for item in current
        ):
            blocks.append("\n".join(current).strip())
            current = [line]
        else:
            current.append(line)
    if current:
        blocks.append("\n".join(current).strip())
    return [block for block in blocks if block]


def _pack_blocks(blocks: list[str]) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    current_length = 0
    for block in blocks:
        if len(block) > CHUNK_TARGET_CHARS:
            if current:
                chunks.append("\n\n".join(current))
                current = []
                current_length = 0
            for index in range(0, len(block), CHUNK_TARGET_CHARS):
                chunks.append(block[index : index + CHUNK_TARGET_CHARS])
            continue

        if current and current_length + len(block) + 2 > CHUNK_TARGET_CHARS:
            chunks.append("\n\n".join(current))
            current = []
            current_length = 0
        current.append(block)
        current_length += len(block) + 2

    if current:
        chunks.append("\n\n".join(current))
    return [chunk.strip() for chunk in chunks if chunk.strip()]


def _split_sections(section: ExtractedSection) -> list[str]:
    heading_blocks = _split_on_headings(section.text)
    if len(heading_blocks) > 1:
        chunks: list[str] = []
        for heading_block in heading_blocks:
            chunks.extend(_pack_blocks([heading_block]))
    else:
        blocks = [block.strip() for block in re.split(r"\n\s*\n", section.text) if block.strip()]
        chunks = _pack_blocks(blocks or [section.text.strip()])
    return chunks


def _strip_headings(content: str) -> str:
    """去掉片段里的 Markdown 标题行，只留下正文。"""
    body = "\n".join(line for line in content.splitlines() if not HEADING_PATTERN.match(line))
    return body.strip()


def _title_for_chunk(content: str, fallback: str) -> str:
    for line in content.splitlines():
        normalized = line.strip().lstrip("#").strip()
        if normalized:
            return normalized[:80]
    return fallback


def _dedupe_title(candidate: str, used: set[str]) -> str:
    """同一文件里标题重名时才追加序号，避免无意义的「· 2」「· 3」。"""
    title = candidate
    index = 2
    while title in used:
        title = f"{candidate} · {index}"
        index += 1
    used.add(title)
    return title


def _is_stub_chunk(content: str) -> bool:
    """判断片段是否只是个“壳”。

    带标题的片段按「去掉标题后的正文长度」衡量——「小节标题 + 一句话」是正常的知识
    单元（定义、公式、要点），不能因为整体短就报错；只有标题下面确实没有内容才算问题。
    无标题的散段仍按总长度衡量，因为那通常意味着页码、页眉页脚或解析残留。
    """
    body = _strip_headings(content)
    if body != content.strip():
        return len(body) < SHORT_BODY_MIN_CHARS
    return len(content) < CHUNK_MIN_CHARS


def _stub_detail(content: str, title: str) -> str:
    body = _strip_headings(content)
    if body != content.strip():
        return (
            f"「{title}」标题下只有 {len(body)} 个字符的正文，"
            "可能只有小标题，或者正文在解析时丢失。"
        )
    return f"「{title}」只有 {len(content)} 个字符，可能是页码、页眉页脚或解析残留。"


def _open_issue(
    session: Session,
    batch: Batch,
    *,
    severity: str,
    code: str,
    title: str,
    detail: str,
    suggestion: str | None = None,
    asset_id: str | None = None,
    unit_id: str | None = None,
) -> None:
    session.add(
        QualityIssue(
            batch_id=batch.id,
            asset_id=asset_id,
            unit_id=unit_id,
            severity=severity,
            code=code,
            title=title,
            detail=detail,
            suggestion=suggestion,
        )
    )


def _add_missing_classification_issues(session: Session, batch: Batch) -> None:
    fields = ATTRIBUTE_FIELDS.get(batch.purpose, [])
    for field in fields:
        if not field.get("required"):
            continue
        value = batch.attributes.get(field["key"])
        if value and value != "未确定":
            continue
        label = REQUIRED_ATTRIBUTE_LABELS.get(field["key"], field["label"])
        _open_issue(
            session,
            batch,
            severity="warning",
            code="missing_classification",
            title=f"{label}尚未确认",
            detail=f"该批次没有完整的{label}信息，Agent 使用时可能跨范围检索。",
            suggestion=f"补充或确认资料的{label}后再导入知识库。",
        )


def _add_asset_issue(
    session: Session, batch: Batch, asset: SourceAsset, *, severity: str, title: str, detail: str
) -> None:
    _open_issue(
        session,
        batch,
        asset_id=asset.id,
        severity=severity,
        code="asset_processing_error",
        title=title,
        detail=detail,
        suggestion="检查原始文件后重新处理，或先转为可解析的文档格式。",
    )


def _evidence_snippet(text: str, term: str, radius: int = 52) -> str:
    """截取包含关键词的上下文，去掉 Markdown 标题符号，保证是可直接引用的原句。"""
    body = _strip_headings(text)
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    normalized = " ".join(lines)
    position = normalized.find(term)
    if position < 0:
        return normalized[: radius * 2].strip()
    start = max(0, position - radius)
    end = min(len(normalized), position + len(term) + radius)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(normalized) else ""
    return f"{prefix}{normalized[start:end].strip()}{suffix}"


def _build_relations(
    session: Session,
    batch: Batch,
    units: list[KnowledgeUnit],
    skip_pairs: set[frozenset[str]] | None = None,
) -> None:
    if batch.purpose != "tourism_guide" or len(units) < 2:
        return

    skip = skip_pairs or set()
    by_topic: dict[str, list[KnowledgeUnit]] = {}
    for unit in units:
        for topic in unit.metadata_json.get("topics", []):
            by_topic.setdefault(topic, []).append(unit)

    created: set[tuple[str, str, str]] = set()
    relation_count = 0
    for topic, topic_units in by_topic.items():
        if len(topic_units) < 2:
            continue
        for index, source in enumerate(topic_units):
            for target in topic_units[index + 1 :]:
                if source.id == target.id:
                    continue
                if frozenset((source.id, target.id)) in skip:
                    continue
                key = (source.id, target.id, topic)
                if key in created:
                    continue
                created.add(key)
                session.add(
                    KnowledgeRelation(
                        batch_id=batch.id,
                        source_unit_id=source.id,
                        target_unit_id=target.id,
                        relation_type="shared_cultural_topic",
                        label=f"同属「{topic}」",
                        evidence_source=_evidence_snippet(source.content, topic),
                        evidence_target=_evidence_snippet(target.content, topic),
                        confidence=64,
                    )
                )
                relation_count += 1
                if relation_count >= 30:
                    return


def _write_llm_relations(
    session: Session, batch: Batch, drafts: list[RelationDraft]
) -> set[frozenset[str]]:
    """写入模型建议的关系，返回已占用的片段对，供规则补充时去重。"""
    pairs: set[frozenset[str]] = set()
    for draft in drafts:
        session.add(
            KnowledgeRelation(
                batch_id=batch.id,
                source_unit_id=draft.source_unit_id,
                target_unit_id=draft.target_unit_id,
                relation_type=draft.relation_type,
                label=draft.label,
                evidence_source=draft.evidence_source,
                evidence_target=draft.evidence_target,
                confidence=draft.confidence,
            )
        )
        pairs.add(frozenset((draft.source_unit_id, draft.target_unit_id)))
    return pairs


def _process_asset(session: Session, batch: Batch, asset: SourceAsset) -> tuple[int, int]:
    issue_count = 0
    path = Path(asset.stored_path)
    try:
        sections = extract_sections(path)
    except UnsupportedFileError as exc:
        asset.status = "needs_attention"
        asset.error_message = str(exc)
        _add_asset_issue(
            session,
            batch,
            asset,
            severity="error",
            title="当前无法处理该资料",
            detail=str(exc),
        )
        return 0, 1
    except EmptyDocumentError as exc:
        asset.status = "needs_attention"
        asset.error_message = str(exc)
        _add_asset_issue(
            session, batch, asset, severity="error", title="没有识别到文字", detail=str(exc)
        )
        return 0, 1
    except Exception as exc:  # noqa: BLE001
        asset.status = "needs_attention"
        asset.error_message = f"文件解析失败：{exc}"
        _add_asset_issue(
            session,
            batch,
            asset,
            severity="error",
            title="文件解析失败",
            detail=f"处理 {asset.filename} 时发生错误，文件可能损坏或受密码保护。",
        )
        return 0, 1

    asset_units: list[KnowledgeUnit] = []
    used_titles: set[str] = set()
    total_chunks = 0
    for section in sections:
        detected = detect_attributes(section.text, batch.purpose)
        chunks = _split_sections(section)
        total_chunks += len(chunks)
        for chunk_index, chunk in enumerate(chunks[:MAX_UNITS_PER_ASSET], start=1):
            # 标题单独存 title，正文里不再重复标题行，避免预览和交付时出现两遍标题。
            body = _strip_headings(chunk) or chunk
            # 类型与主题仍按“标题 + 正文”判断，标题里的信号往往最强。
            title = _dedupe_title(_title_for_chunk(chunk, section.title), used_titles)
            unit_type = infer_unit_type(chunk, batch.purpose, title)
            metadata = dict(batch.attributes)
            metadata.update(
                {
                    "detected_attributes": detected,
                    "topics": detect_topics(chunk),
                    "purpose": batch.purpose,
                    "scope_type": batch.scope_type,
                    "industry_code": batch.industry_code,
                    "chain_code": batch.chain_code,
                    "enterprise_id": batch.enterprise_id,
                }
            )
            confidence = section.confidence
            metadata["pipeline_version"] = "deterministic-0.1"
            unit = KnowledgeUnit(
                batch_id=batch.id,
                asset_id=asset.id,
                unit_type=unit_type,
                title=title,
                content=body,
                metadata_json=metadata,
                source_locator=f"{section.locator} / 片段 {chunk_index}",
                position=len(asset_units) + 1,
                confidence=confidence,
                status="auto_checked",
            )
            session.add(unit)
            session.flush()
            asset_units.append(unit)

            if _is_stub_chunk(chunk):
                _open_issue(
                    session,
                    batch,
                    asset_id=asset.id,
                    unit_id=unit.id,
                    severity="warning",
                    code="short_content",
                    title="知识片段内容过短",
                    detail=_stub_detail(chunk, title),
                    suggestion="检查原文，必要时合并到相邻知识片段或忽略该片段。",
                )
                issue_count += 1

    if not asset_units:
        asset.status = "needs_attention"
        asset.error_message = "未生成知识单元"
        _add_asset_issue(
            session,
            batch,
            asset,
            severity="error",
            title="未生成知识单元",
            detail="文件中没有足够的内容用于生成知识片段。",
        )
        return 0, issue_count + 1

    asset.status = "processed"
    asset.unit_count = len(asset_units)
    if total_chunks > MAX_UNITS_PER_ASSET:
        _open_issue(
            session,
            batch,
            asset_id=asset.id,
            severity="warning",
            code="unit_limit_reached",
            title="单个文件的知识片段较多",
            detail=f"{asset.filename} 超过 {MAX_UNITS_PER_ASSET} 个片段，本次只处理了前 {MAX_UNITS_PER_ASSET} 个。",
            suggestion="将大文件拆分后重新上传，便于核对和后续更新。",
        )
        issue_count += 1
    return len(asset_units), issue_count


def _refresh_batch_counts(session: Session, batch: Batch) -> None:
    batch.total_assets = session.scalar(
        select(func.count()).select_from(SourceAsset).where(SourceAsset.batch_id == batch.id)
    ) or 0
    batch.total_units = session.scalar(
        select(func.count()).select_from(KnowledgeUnit).where(KnowledgeUnit.batch_id == batch.id)
    ) or 0
    batch.total_issues = session.scalar(
        select(func.count()).select_from(QualityIssue).where(QualityIssue.batch_id == batch.id)
    ) or 0
    batch.open_issues = session.scalar(
        select(func.count())
        .select_from(QualityIssue)
        .where(QualityIssue.batch_id == batch.id, QualityIssue.status == "open")
    ) or 0


def _run_enrichment(
    session: Session,
    batch: Batch,
    units: list[KnowledgeUnit],
    settings: Settings,
) -> set[frozenset[str]]:
    """规则切分之后的大模型增强。任何失败都只降级，不让批次失败。

    返回模型已经占用过的片段对，规则补充关系时跳过，避免同一对片段出现两条关系。
    """
    client = build_client(settings)
    batch.engine = "rules"
    batch.engine_model = None
    batch.engine_note = None
    if client is None or not units:
        return set()

    selected = units[: client.max_units]
    notes: list[str] = []
    report = None
    try:
        report = enrich_units(session, client, batch, selected)
    except Exception as exc:  # noqa: BLE001
        logger.warning("大模型增强异常：%s", exc)
        notes.append("大模型增强过程中出现异常，本次保留规则抽取的内容。")

    batch.engine_model = client.model
    pairs: set[frozenset[str]] = set()
    if report and report.units_enhanced:
        batch.engine = "llm"
        try:
            drafts, relation_failures = suggest_relations(client, batch, selected)
        except Exception as exc:  # noqa: BLE001
            logger.warning("大模型关系发现异常：%s", exc)
            drafts, relation_failures = [], 1
        report.failed_calls += relation_failures
        pairs = _write_llm_relations(session, batch, drafts)
        session.flush()

    if report is None or not report.units_enhanced:
        notes.append("大模型没有返回可用的结果，本次保留了规则抽取的内容。")
    elif report.failed_calls:
        notes.append(f"有 {report.failed_calls} 次模型调用失败，相关片段保留规则结果。")
    if len(units) > len(selected):
        notes.append(
            f"批次共 {len(units)} 个片段，本次只把前 {len(selected)} 个交给模型，其余保留规则结果。"
        )
    if report and report.attribute_suggestions:
        notes.append("模型根据原文推断出部分分类属性，已列为待确认项。")
    batch.engine_note = "；".join(notes) if notes else None
    return pairs


def process_batch(
    session_factory: sessionmaker[Session],
    batch_id: str,
    settings: Settings | None = None,
) -> None:
    session = session_factory()
    try:
        batch = session.get(Batch, batch_id)
        if not batch:
            return
        batch.status = "processing"
        batch.error_message = None
        batch.engine_note = None
        session.commit()

        session.execute(delete(KnowledgeRelation).where(KnowledgeRelation.batch_id == batch.id))
        session.execute(delete(QualityIssue).where(QualityIssue.batch_id == batch.id))
        session.execute(delete(KnowledgeUnit).where(KnowledgeUnit.batch_id == batch.id))
        session.flush()

        assets = list(
            session.scalars(
                select(SourceAsset)
                .where(SourceAsset.batch_id == batch.id)
                .order_by(SourceAsset.created_at)
            )
        )
        for asset in assets:
            asset.unit_count = 0
            asset.error_message = None
            asset.status = "processing"
        session.commit()

        _add_missing_classification_issues(session, batch)
        all_units: list[KnowledgeUnit] = []
        for asset in assets:
            _, _ = _process_asset(session, batch, asset)
            session.flush()
            all_units.extend(
                session.scalars(
                    select(KnowledgeUnit)
                    .where(KnowledgeUnit.asset_id == asset.id)
                    .order_by(KnowledgeUnit.position)
                )
            )

        session.flush()
        pairs = _run_enrichment(session, batch, all_units, settings or get_settings())
        _build_relations(session, batch, all_units, skip_pairs=pairs)
        _refresh_batch_counts(session, batch)
        batch.status = "pending_review" if batch.open_issues else "ready"
        batch.updated_at = utcnow()
        session.commit()
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        batch = session.get(Batch, batch_id)
        if batch:
            batch.status = "failed"
            batch.error_message = f"处理任务失败：{exc}"
            batch.updated_at = utcnow()
            session.commit()
    finally:
        session.close()
