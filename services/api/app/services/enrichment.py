"""大模型增强层。

确定性规则负责「切得开、留得下」：片段边界、来源位置、短内容提示都是规则给的。
这里补上规则做不好的部分：这个片段到底是什么、能回答什么问题、和别的片段有什么
关系、还有哪些地方需要人确认。

两个原则：
1. 不改写正文。模型只提交标题、摘要、标签、类型和置信度，正文永远是原文切片，
   交付给 Agent 的内容必须能逐句回溯到资料。
2. 失败不阻塞。单次调用失败只记录，其余片段继续处理；全部失败时由调用方退回规则。
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.catalog import ATTRIBUTE_FIELDS, REQUIRED_ATTRIBUTE_LABELS
from app.integrations.llm import LLMClient, LLMError
from app.models import Batch, KnowledgeUnit, QualityIssue

logger = logging.getLogger(__name__)

MAX_CONTENT_CHARS = 1200
MAX_TITLE_CHARS = 48
MAX_SUMMARY_CHARS = 120
MAX_TOPICS = 6
MAX_ISSUES = 12
MAX_RELATIONS = 24

UNIT_TYPES = {
    "knowledge_point",
    "question",
    "artifact",
    "person",
    "narrative",
    "service_note",
    "section",
}
TYPES_BY_PURPOSE = {
    "education_tutoring": {"knowledge_point", "question"},
    "tourism_guide": {"artifact", "person", "narrative", "service_note"},
    "general": UNIT_TYPES,
}

RELATION_TYPES = {
    "same_dynasty": "同朝代",
    "same_person": "同人物",
    "same_region": "同地域",
    "same_cultural_theme": "同文化主题",
    "prerequisite": "前置知识",
    "contrast": "易混对比",
    "extension": "延伸讲解",
}

SYSTEM_PROMPT = (
    "你是一名严谨的知识数据加工员，负责把原始资料整理成一对一 AI Agent 可以直接引用的知识片段。"
    "你只做判断、提炼和质检：不改写原文事实，不补充原文没有的信息，拿不准就降低置信度并明确提出疑问。"
    "你的输出必须是 JSON，不要输出解释、不要使用 Markdown 代码块。"
)

PURPOSE_GUIDANCE = {
    "education_tutoring": (
        "【服务对象】中学生一对一提分辅导 Agent。学生会按学科、年级、教材版本提问，"
        "跨年级或跨版本的内容会直接导致讲错。\n"
        "【片段类型】knowledge_point（概念、定义、公式、定理、方法、易错点）、"
        "question（例题、习题、真题，包含题干与解法）。\n"
        "【摘要要求】写清这个片段能回答什么问题，例如“勾股定理的逆定理与直角三角形的判定步骤”。\n"
        "【主题标签】知识点名称、章节或数学思想，例如“勾股定理”“数形结合”。\n"
        "【entities 字段】subject（学科）、grade（年级）、publisher（出版社）、"
        "semester（上册/下册）、knowledge_point（知识点）。\n"
        "【质检关注】缺少适用年级或教材版本、答案与解析不完整、公式在解析中丢失、题干与答案不匹配。"
    ),
    "tourism_guide": (
        "【服务对象】5A 景区与展馆的一对一导览 Agent。讲解要能旁征博引：同一件文物要能关联"
        "朝代、地域、人物、文化主题和典型事件，而不是只背一段讲解词。\n"
        "【片段类型】artifact（展品、文物、收藏）、person（人物）、"
        "narrative（讲解段落、场景描述）、service_note（开放时间、票价、预约、临时封闭等服务信息）。\n"
        "【摘要要求】一句话说明这适合回答游客的什么问题，例如“竹林七贤砖画的年代、出土地点与画面内容”。\n"
        "【主题标签】朝代、文化主题、地域、典型事件，例如“六朝”“砖画”“江南文化”。\n"
        "【entities 字段】dynasty（朝代）、region（地域）、venue（场馆）、person（人物数组）、"
        "artifact（展品名）、event（典型事件）。\n"
        "【质检关注】讲解词缺少文物年代或出土地点、服务信息没有标注生效日期、同一文物前后说法矛盾。"
    ),
    "general": (
        "【服务对象】通用知识检索 Agent，用户会用它查制度、流程和事实。\n"
        "【片段类型】section（资料章节）、knowledge_point（可独立引用的知识）、"
        "question（问答）、narrative（叙述性内容）、service_note（操作或服务说明）。\n"
        "【摘要要求】一句话说明这段内容能回答什么问题。\n"
        "【主题标签】3 到 6 个可用于检索的主题词。\n"
        "【entities 字段】按内容给出，键名用简短中文，值必须是原文出现过的词。\n"
        "【质检关注】内容过短无法引用、缺少关键限定条件、明显重复、与标题不符。"
    ),
}

OUTPUT_SHAPE = (
    '{"units":[{"id":"u1","unit_type":"knowledge_point","title":"不超过 24 字",'
    '"summary":"不超过 80 字","topics":["最多 6 个"],"entities":{},"attributes":{},'
    '"confidence":82,"issues":[{"severity":"warning","title":"问题标题",'
    '"detail":"问题说明","suggestion":"建议怎么处理"}]}]}'
)

ATTRIBUTE_ALIASES = {
    "人教版": "人民教育出版社",
    "苏教版": "江苏凤凰教育出版社",
    "北师大版": "北京师范大学出版社",
    "部编版": "人民教育出版社",
    "统编版": "人民教育出版社",
    # 年级两种叫法都要能归一：教材常写「八年级」，目录里存「初二」。
    "七年级": "初一",
    "八年级": "初二",
    "九年级": "初三",
}


@dataclass(slots=True)
class EnrichmentReport:
    model: str
    units_seen: int = 0
    units_enhanced: int = 0
    failed_calls: int = 0
    issues: int = 0
    attribute_suggestions: int = 0
    relations: int = 0
    notes: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RelationDraft:
    source_unit_id: str
    target_unit_id: str
    relation_type: str
    label: str
    evidence_source: str
    evidence_target: str
    confidence: int


def _clip(text: str, limit: int) -> str:
    cleaned = re.sub(r"\s+", " ", text or "").strip()
    return cleaned if len(cleaned) <= limit else f"{cleaned[:limit]}…"


def _normalize(text: str) -> str:
    """比对证据时只关心字，不关心空格和 Markdown 符号。"""
    return re.sub(r"[\s#*_>`\-—…]", "", text or "")


def _as_int(value: Any, default: int) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(0, min(100, number))


def _as_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return _clip(value.strip().strip("#").strip(), limit)


def _as_str_list(value: Any, *, limit: int, item_limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    items = [_as_text(item, item_limit) for item in value]
    return [item for item in dict.fromkeys(items) if item][:limit]


def _as_entities(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    entities: dict[str, Any] = {}
    for key, item in list(value.items())[:8]:
        if not isinstance(key, str) or len(key) > 24:
            continue
        if isinstance(item, list):
            cleaned = _as_str_list(item, limit=5, item_limit=30)
            if cleaned:
                entities[key] = cleaned
        elif isinstance(item, str):
            text = _as_text(item, 60)
            if text:
                entities[key] = text
        elif isinstance(item, (int, float)):
            entities[key] = item
    return entities


def _normalize_attribute(value: Any, options: list[str] | None) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > 40:
        return None
    text = ATTRIBUTE_ALIASES.get(text, text)
    if not options:
        return text
    if text in options:
        return text
    for option in options:
        if option and (option in text or text in option):
            return option
    return None


def _chunk_units(units: list[KnowledgeUnit], size: int) -> list[list[KnowledgeUnit]]:
    return [units[index : index + size] for index in range(0, len(units), size)]


def _batch_context(batch: Batch) -> str:
    scope_labels = {"industry": "行业知识", "chain": "产业知识", "enterprise": "企业知识"}
    lines = [
        f"知识归属：{scope_labels.get(batch.scope_type, batch.scope_type)}",
        f"行业 / 产业环节：{batch.industry_name} / {batch.chain_name}",
        f"处理模板：{batch.template_name}",
    ]
    if batch.enterprise_name:
        lines.append(f"企业主体：{batch.enterprise_name}")
    known = [
        f"{field['label']}={batch.attributes.get(field['key'])}"
        for field in ATTRIBUTE_FIELDS.get(batch.purpose, [])
        if batch.attributes.get(field["key"]) not in (None, "", "未确定")
    ]
    lines.append("已知分类属性：" + ("；".join(known) if known else "（未填写，请从原文判断）"))
    return "\n".join(lines)


def _unit_block(ref: str, unit: KnowledgeUnit) -> str:
    return f"--- {ref} ---\n标题：{unit.title}\n正文：{_clip(unit.content, MAX_CONTENT_CHARS)}"


def _build_units_prompt(batch: Batch, refs: dict[str, KnowledgeUnit]) -> str:
    guidance = PURPOSE_GUIDANCE.get(batch.purpose, PURPOSE_GUIDANCE["general"])
    blocks = "\n\n".join(_unit_block(ref, unit) for ref, unit in refs.items())
    return (
        f"{guidance}\n\n【本批次的分类上下文】\n{_batch_context(batch)}\n\n"
        f"【输出 JSON 结构】\n{OUTPUT_SHAPE}\n\n"
        "【规则】\n"
        "- 必须为下面每个片段返回一条记录，id 原样返回，不要合并、不要拆分；\n"
        "- title 不超过 24 字，去掉序号、书名号和句末标点；\n"
        "- summary 是给 Agent 判断“该不该引用”的一句话，不超过 80 字；\n"
        "- topics 最多 6 个，每个不超过 12 字；\n"
        "- confidence 表示“可以直接给 Agent 使用”的把握，0 到 100 的整数；\n"
        "- 确实有问题才写 issues，没有问题返回空数组；每条问题都要写清依据；\n"
        "- attributes 只填能从原文确定的分类，不确定就不要写。\n\n"
        f"【待处理片段】\n{blocks}"
    )


def _apply_unit_result(
    unit: KnowledgeUnit,
    item: dict[str, Any],
    batch: Batch,
    model: str,
) -> bool:
    allowed_types = TYPES_BY_PURPOSE.get(batch.purpose, UNIT_TYPES)
    metadata = dict(unit.metadata_json or {})
    changed = False

    unit_type = item.get("unit_type")
    if isinstance(unit_type, str) and unit_type in allowed_types:
        if unit.unit_type != unit_type:
            metadata.setdefault("unit_type_rule", unit.unit_type)
            unit.unit_type = unit_type
            changed = True

    title = _as_text(item.get("title"), MAX_TITLE_CHARS)
    if title and title != unit.title:
        metadata.setdefault("title_rule", unit.title)
        unit.title = title
        changed = True

    summary = _as_text(item.get("summary"), MAX_SUMMARY_CHARS)
    if summary:
        metadata["summary"] = summary
        changed = True

    topics = _as_str_list(item.get("topics"), limit=MAX_TOPICS, item_limit=16)
    if topics:
        existing = [topic for topic in metadata.get("topics", []) if isinstance(topic, str)]
        metadata["topics"] = list(dict.fromkeys([*topics, *existing]))[: MAX_TOPICS + 4]
        changed = True

    entities = _as_entities(item.get("entities"))
    if entities:
        metadata["entities"] = entities
        changed = True

    if "confidence" in item:
        metadata["confidence_rule"] = unit.confidence
        unit.confidence = _as_int(item.get("confidence"), unit.confidence)
        changed = True

    attributes = item.get("attributes")
    if isinstance(attributes, dict) and attributes:
        metadata["detected_attributes_llm"] = attributes

    metadata["engine"] = "llm"
    metadata["llm_model"] = model
    metadata["pipeline_version"] = "llm-0.1"
    unit.metadata_json = metadata
    return changed


def _open_llm_issue(
    session: Session,
    batch: Batch,
    *,
    unit: KnowledgeUnit,
    severity: str,
    title: str,
    detail: str,
    suggestion: str | None,
) -> None:
    session.add(
        QualityIssue(
            batch_id=batch.id,
            asset_id=unit.asset_id,
            unit_id=unit.id,
            severity=severity if severity in {"warning", "info"} else "warning",
            code="llm_review",
            title=_clip(title, 80),
            detail=_clip(detail, 400),
            suggestion=_clip(suggestion, 200) if suggestion else None,
        )
    )


def _suggest_missing_attributes(
    session: Session, batch: Batch, votes: dict[str, Counter[str]]
) -> int:
    """模型从原文读出的分类只作为待确认建议，绝不直接改批次属性。"""
    created = 0
    for attribute_field in ATTRIBUTE_FIELDS.get(batch.purpose, []):
        if not attribute_field.get("required"):
            continue
        current = batch.attributes.get(attribute_field["key"])
        if current not in (None, "", "未确定"):
            continue
        counter = votes.get(attribute_field["key"])
        if not counter:
            continue
        value, count = counter.most_common(1)[0]
        if count < 2 and sum(counter.values()) > 1:
            continue
        label = REQUIRED_ATTRIBUTE_LABELS.get(attribute_field["key"], attribute_field["label"])
        session.add(
            QualityIssue(
                batch_id=batch.id,
                severity="info",
                code="suggested_attribute",
                title=f"模型判断{label}为「{value}」",
                detail=(
                    f"资料里没有明确写出{label}，模型根据 {count} 个片段的措辞推断为「{value}」。"
                    "这类属性会决定 Agent 的检索范围，需要人工确认。"
                ),
                suggestion=f"核对后把{label}补充为「{value}」，或填写正确值。",
            )
        )
        created += 1
    return created


def enrich_units(
    session: Session,
    client: LLMClient,
    batch: Batch,
    units: list[KnowledgeUnit],
) -> EnrichmentReport:
    report = EnrichmentReport(model=client.model)
    report.units_seen = len(units)
    votes: dict[str, Counter[str]] = {}
    issue_count = 0
    field_options = {
        field["key"]: field.get("options") for field in ATTRIBUTE_FIELDS.get(batch.purpose, [])
    }

    for chunk in _chunk_units(units, client.units_per_call):
        refs = {f"u{index}": unit for index, unit in enumerate(chunk, start=1)}
        try:
            reply = client.complete_json(
                system=SYSTEM_PROMPT,
                user=_build_units_prompt(batch, refs),
                max_tokens=700 + 260 * len(chunk),
            )
        except LLMError as exc:
            logger.warning("大模型片段加工失败：%s", exc)
            report.failed_calls += 1
            continue

        items = reply.data.get("units") if isinstance(reply.data, dict) else reply.data
        if not isinstance(items, list):
            report.failed_calls += 1
            continue

        by_ref = {ref: unit for ref, unit in refs.items()}
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            ref = item.get("id")
            unit = by_ref.get(ref) if isinstance(ref, str) else None
            # id 对不上时按顺序兜底，但只在数量吻合时使用，避免张冠李戴。
            if unit is None and len(items) == len(chunk) and index < len(chunk):
                unit = chunk[index]
            if unit is None:
                continue

            if _apply_unit_result(unit, item, batch, reply.model):
                report.units_enhanced += 1

            for issue in (item.get("issues") or [])[:2]:
                if issue_count >= MAX_ISSUES or not isinstance(issue, dict):
                    break
                title = _as_text(issue.get("title"), 80)
                detail = _as_text(issue.get("detail"), 400)
                if not title or not detail:
                    continue
                _open_llm_issue(
                    session,
                    batch,
                    unit=unit,
                    severity=str(issue.get("severity") or "warning"),
                    title=title,
                    detail=detail,
                    suggestion=_as_text(issue.get("suggestion"), 200) or None,
                )
                issue_count += 1

            attributes = item.get("attributes")
            if isinstance(attributes, dict):
                for key, raw in attributes.items():
                    if key not in field_options:
                        continue
                    value = _normalize_attribute(raw, field_options[key])
                    if value:
                        votes.setdefault(key, Counter())[value] += 1

    report.issues = issue_count
    report.attribute_suggestions = _suggest_missing_attributes(session, batch, votes)
    return report


def _relation_prompt(batch: Batch, units: dict[str, KnowledgeUnit]) -> str:
    guidance = PURPOSE_GUIDANCE.get(batch.purpose, PURPOSE_GUIDANCE["general"])
    catalog = "\n".join(
        f"{ref} | {unit.title} | {_clip((unit.metadata_json or {}).get('summary') or unit.content, 90)}"
        for ref, unit in units.items()
    )
    type_list = "、".join(f"{code}（{label}）" for code, label in RELATION_TYPES.items())
    return (
        f"{guidance}\n\n【任务】在下面的知识片段之间寻找对 Agent 有价值的关系候选。"
        "目标不是找相似，而是让 Agent 能把两段内容连起来讲。\n\n"
        f"【允许的关系类型】{type_list}\n\n"
        "【要求】\n"
        "- 只连真正能互相印证的片段，不要为了凑数；\n"
        "- 每条关系必须给出两端原文中的证据句，必须是原文里连续出现的一段话，10 到 80 字；\n"
        "- label 不超过 18 字，说明这层关系对讲解有什么用；\n"
        "- confidence 0 到 100；最多返回 12 条，宁可少不要编；\n"
        "- 找不到可信关系就返回空数组。\n\n"
        '【输出】{"relations":[{"source":"u1","target":"u3","type":"same_dynasty",'
        '"label":"同属六朝，可串联讲解","evidence_source":"原文片段","'
        '"evidence_target":"原文片段","confidence":72}]}\n\n'
        f"【知识片段】\n{catalog}"
    )


def _verify_evidence(evidence: Any, unit: KnowledgeUnit) -> tuple[str, bool]:
    text = _as_text(evidence, 160)
    if text and _normalize(text) and _normalize(text) in _normalize(unit.content):
        return text, True
    return _clip(unit.content, 80), False


def suggest_relations(
    client: LLMClient,
    batch: Batch,
    units: list[KnowledgeUnit],
) -> tuple[list[RelationDraft], int]:
    if len(units) < 2:
        return [], 0
    refs_map = {f"u{index}": unit for index, unit in enumerate(units, start=1)}
    try:
        reply = client.complete_json(
            system=SYSTEM_PROMPT,
            user=_relation_prompt(batch, refs_map),
            max_tokens=1600,
        )
    except LLMError as exc:
        logger.warning("大模型关系发现失败：%s", exc)
        return [], 1

    items = reply.data.get("relations") if isinstance(reply.data, dict) else reply.data
    if not isinstance(items, list):
        return [], 1

    drafts: list[RelationDraft] = []
    seen: set[tuple[str, str, str]] = set()
    for item in items:
        if len(drafts) >= MAX_RELATIONS or not isinstance(item, dict):
            break
        source = refs_map.get(str(item.get("source")))
        target = refs_map.get(str(item.get("target")))
        relation_type = item.get("type")
        if source is None or target is None or source.id == target.id:
            continue
        if relation_type not in RELATION_TYPES:
            continue
        key = (source.id, target.id, relation_type)
        if key in seen:
            continue
        seen.add(key)
        evidence_source, ok_source = _verify_evidence(item.get("evidence_source"), source)
        evidence_target, ok_target = _verify_evidence(item.get("evidence_target"), target)
        confidence = _as_int(item.get("confidence"), 65)
        if not (ok_source and ok_target):
            # 引文对不上原文就降权，人工复核时一眼能看出这条不够硬。
            confidence = max(30, confidence - 20)
        label = _as_text(item.get("label"), 18) or f"同属{RELATION_TYPES[relation_type]}"
        drafts.append(
            RelationDraft(
                source_unit_id=source.id,
                target_unit_id=target.id,
                relation_type=relation_type,
                label=label,
                evidence_source=evidence_source,
                evidence_target=evidence_target,
                confidence=confidence,
            )
        )
    return drafts, 0
