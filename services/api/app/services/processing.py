from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.catalog import ATTRIBUTE_FIELDS, REQUIRED_ATTRIBUTE_LABELS
from app.config import Settings, get_settings
from app.integrations.llm import build_client
from app.models import Batch, KnowledgeRelation, KnowledgeUnit, QualityIssue, SourceAsset, utcnow
from app.services import paragraphs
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
from app.services.jobs import JobFatalError, report_progress

MAX_UNITS_PER_ASSET = 80
CHUNK_TARGET_CHARS = 900
# 无标题的散段：低于该长度基本是页码、页眉页脚或解析残留。
CHUNK_MIN_CHARS = 60
# 有标题的片段：去掉标题后正文低于该长度，说明标题下面其实没有内容。
SHORT_BODY_MIN_CHARS = 24
# 图片识别的平均置信度低于这个值就开一条待确认项。识别错字不会被发现，
# 只会被 Agent 直接引用出去，所以宁可不厌其烦地提醒。
OCR_REVIEW_THRESHOLD = 0.75
# 语音转写的同一道理，阈值稍低：口音与环境噪音天生拉低分数，
# 但低于 0.65 基本意味着这段讲解需要人听着核对一遍。
ASR_REVIEW_THRESHOLD = 0.65

HEADING_PATTERN = re.compile(r"^\s{0,3}#{1,6}\s+\S")
# 教材、教案、PDF 转出的资料里，小节标题多数是中文序号而不是 Markdown 的 #。
# 只认 # 会让一份正常分节的章节整体变成一个知识单元，后面的小节全部埋在里面。
CN_HEADING_PATTERN = re.compile(
    r"^\s*(?:"
    r"[一二三四五六七八九十]+\s*[、.．]"
    r"|第\s*[一二三四五六七八九十百]+\s*[节章部讲]"
    r"|（\s*[一二三四五六七八九十]+\s*）"
    r"|[（(]\s*\d+\s*[）)]"
    r")\s*\S"
)
# 中文序号标题长度有限。放宽到 40 字是为了容下「三、从微观角度解释质量守恒定律」这类
# 一句话小结，同时避免把「三、四年间……」这种正文误判成标题。
CN_HEADING_MAX_CHARS = 40
# 中文序号后面跟的是标题短语，不会带句读。「三、四年间，他一直在这里工作。」
# 这种正文句子正是靠标点被挡掉的。
CN_HEADING_BODY_PUNCTUATION = "，。！？；："

# PDF 转出常见的页眉页脚：单独成段的「第 14 页」「- 12 -」「Page 3」。
# 这些行不是知识，直接建成知识单元会污染交付内容。
PAGE_NOISE_PATTERN = re.compile(
    r"^\s*(?:"
    r"第\s*\d+\s*页(?:\s*[/／]\s*共\s*\d+\s*页)?"
    r"|[-—–]\s*\d+\s*[-—–]"
    r"|page\s*\d+(?:\s*(?:of|/)\s*\d+)?"
    r")",
    re.IGNORECASE,
)
PAGE_NOISE_MAX_CHARS = 40


def _is_heading(line: str) -> bool:
    """判断一行是不是小节标题。"""
    if HEADING_PATTERN.match(line):
        return True
    stripped = line.strip()
    if not stripped or len(stripped) > CN_HEADING_MAX_CHARS:
        return False
    if any(mark in stripped for mark in CN_HEADING_BODY_PUNCTUATION):
        return False
    return bool(CN_HEADING_PATTERN.match(stripped))


def _is_page_noise(chunk: str) -> bool:
    """页眉页脚不算知识，跳过比建成空单元更干净。"""
    stripped = chunk.strip()
    if not stripped or len(stripped) > PAGE_NOISE_MAX_CHARS:
        return False
    return bool(PAGE_NOISE_PATTERN.match(stripped))


# 没有层级标题时，独立成段的短行多半是篇名：古诗的题目、展品名录的条目、术语表的词条。
TITLE_LINE_MAX_CHARS = 10
TITLE_LINE_PUNCTUATION = "，。；：？！、,.;:?!"


def _looks_like_title_line(block: str) -> bool:
    text = block.strip()
    if not text or len(text) > TITLE_LINE_MAX_CHARS:
        return False
    if any(mark in text for mark in TITLE_LINE_PUNCTUATION):
        return False
    # 「第 14 页」这类页眉不能当篇名。
    if text.startswith("第") and any(ch.isdigit() for ch in text):
        return False
    return True

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ProcessingResult:
    units: int
    issues: int


@dataclass(slots=True)
class AssetResult:
    """一份资料的处理结果。

    `created` 是本次新生成的片段数；段落没变时它是 0，`reused` 记着直接复用
    的旧片段 —— 两者加起来才等于这份资料对外的知识总量。
    `superseded` 是本次被新内容取代的旧片段，它们留在原批次里不再参与交付。
    """

    created: int
    issues: int
    reused: list[KnowledgeUnit] = field(default_factory=list)
    superseded: list[KnowledgeUnit] = field(default_factory=list)


def _split_on_headings(text: str) -> list[str]:
    blocks: list[str] = []
    current: list[str] = []
    for line in text.splitlines():
        if _is_heading(line) and any(
            item.strip() and not _is_heading(item) for item in current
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
        chunks = _split_on_title_lines(blocks) if any(
            _looks_like_title_line(block) for block in blocks
        ) else _pack_blocks(blocks or [section.text.strip()])
    return chunks


def _split_on_title_lines(blocks: list[str]) -> list[str]:
    """没有层级标题时，按独立成段的短行切分。

    古诗三首、展品名录、术语表都是这个形态：篇名单独一行，下面是正文。
    按长度打包会把一整组诗合成一个单元，等于交付给 Agent 一个混杂的片段。
    """
    chunks: list[str] = []
    current: list[str] = []
    for block in blocks:
        if _looks_like_title_line(block) and current:
            chunks.append("\n\n".join(current))
            current = []
        current.append(block)
    if current:
        chunks.append("\n\n".join(current))
    return [chunk.strip() for chunk in chunks if chunk.strip()]


def _strip_headings(content: str) -> str:
    """去掉片段里的标题行，只留下正文。"""
    body = "\n".join(line for line in content.splitlines() if not _is_heading(line))
    return body.strip()


def _title_for_chunk(content: str, fallback: str) -> str:
    """取片段标题。

    连续多个标题行（章 → 节 → 小节）时取**最后一个**：它是离正文最近的层级。
    取最外层大标题会让几个小节看起来是同一件事，而且内层小节名会随标题行
    一起被剥掉，读者就再也看不到「一、赵爽弦图」这个信息了。
    """
    headings = [line.strip() for line in content.splitlines() if _is_heading(line)]
    if headings:
        return headings[-1].lstrip("#").strip()[:80]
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
    for spec in fields:
        if not spec.get("required"):
            continue
        value = batch.attributes.get(spec["key"])
        if value and value != "未确定":
            continue
        label = REQUIRED_ATTRIBUTE_LABELS.get(spec["key"], spec["label"])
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
    fresh_ids: set[str] | None = None,
) -> None:
    """按共享文化主题补规则关系。

    `units` 里可能混着复用出来的旧片段（它们在别的批次里）。关系仍然跨越它们
    建起来，但**要求至少一端是本次新处理的片段** —— 否则每次增量都会把上一轮
    已经建过的同样的关系再复制一遍，批次里的关系数只增不减。
    """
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
                if fresh_ids and not (fresh_ids & {source.id, target.id}):
                    # 两端都不是本次变化的片段：上一轮已经建过，不再重复。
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


def _asr_prompt_for(batch: Batch, settings: Settings) -> str | None:
    """把批次的分类属性做成语音转写的领域提示词。

    中文同音字太多：「缠枝莲纹」会被听成「缠织莲文」、「景德镇窑」变成「景德镇姚」，
    模型自己几乎纠不回来。Whisper 支持给一段上下文，把场馆名、学科、出版社这些
    专有名词塞进去，实测能把这些专名纠回来（详见 scripts/check_asr.py 的对照输出）。

    只放名词短语、不放整句话：提示词越长，模型把提示词内容当录音内容吐出来的
    风险越高 —— 那是比同音字更难发现的脏数据。
    """
    parts: list[str] = []
    for value in batch.attributes.values():
        text = str(value).strip() if value is not None else ""
        if text and text != "未确定" and text not in parts:
            parts.append(text)
    for item in (settings.asr_vocabulary or "").replace("，", ",").split(","):
        item = item.strip()
        if item and item not in parts:
            parts.append(item)
    if not parts:
        return None
    return f"以下是关于{'，'.join(parts)[:120]}的讲解录音。"


def _process_asset(
    session: Session,
    batch: Batch,
    asset: SourceAsset,
    settings: Settings | None = None,
) -> AssetResult:
    issue_count = 0
    path = Path(asset.stored_path)
    active = settings or get_settings()
    # 段落级增量只对齐「数据源当前版本」的资料（详见 paragraphs.tracking_target）。
    # 手动上传的批次和历史批次重跑都照旧整份处理，因为没有可比对的上一版。
    target = paragraphs.tracking_target(session, batch.source_feed_id, asset)
    index = paragraphs.load_index(session, *target) if target else {}
    reused: list[KnowledgeUnit] = []
    seen_fingerprints: set[str] = set()
    try:
        sections = extract_sections(path, active, hint=_asr_prompt_for(batch, active))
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
        return AssetResult(created=0, issues=1)
    except EmptyDocumentError as exc:
        asset.status = "needs_attention"
        asset.error_message = str(exc)
        _add_asset_issue(
            session, batch, asset, severity="error",             title="没有识别到文字", detail=str(exc)
        )
        return AssetResult(created=0, issues=1)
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
        return AssetResult(created=0, issues=1)

    asset_units: list[KnowledgeUnit] = []
    used_titles: set[str] = set()
    total_chunks = 0
    skipped_noise = 0
    for section in sections:
        # 机器识别的文字允许有错字，可信度低于阈值时必须让人工看一眼，
        # 而不是当成正常内容交付给 Agent。
        # 云端引擎不给逐行置信度，`ocr_confidence` 是 None —— 那种情况不伪造分数，
        # 由单元置信度（低于原生文字层）与「云端识别」定位串来体现差异。
        if (
            section.ocr
            and section.ocr_confidence is not None
            and section.ocr_confidence < OCR_REVIEW_THRESHOLD
        ):
            _open_issue(
                session,
                batch,
                asset_id=asset.id,
                severity="warning",
                code="low_ocr_confidence",
                title="图片识别质量偏低",
                detail=(
                    f"{asset.filename} 的 {section.locator} 平均识别置信度 "
                    f"{round((section.ocr_confidence or 0) * 100)}%，低于建议值 "
                    f"{round(OCR_REVIEW_THRESHOLD * 100)}%。"
                ),
                suggestion="对照原图核对错字，或换一份更清晰的原件重新上传。",
            )
            issue_count += 1
        if section.asr and (section.asr.get("mean_confidence") or 0) < ASR_REVIEW_THRESHOLD:
            _open_issue(
                session,
                batch,
                asset_id=asset.id,
                severity="warning",
                code="low_asr_confidence",
                title="语音转写质量偏低",
                detail=(
                    f"{asset.filename} 的 {section.locator} 平均转写置信度 "
                    f"{round((section.asr.get('mean_confidence') or 0) * 100)}%，低于建议值 "
                    f"{round(ASR_REVIEW_THRESHOLD * 100)}%。录音可能有噪音、口音或多人在说话。"
                ),
                suggestion="对照原始音视频听一遍这段内容，改掉听错的专有名词与数字。",
            )
            issue_count += 1
        detected = detect_attributes(section.text, batch.purpose)
        raw_chunks = _split_sections(section)
        # 页眉页脚不是知识，建成单元会直接污染交付内容。
        chunks = [chunk for chunk in raw_chunks if not _is_page_noise(chunk)]
        skipped_noise += len(raw_chunks) - len(chunks)
        total_chunks += len(chunks)
        # 指纹先按全部片段算：超出上限未能处理的那些，本次既不算新增也不能判失效 ——
        # 「没轮到它」和「它消失了」是两件事。
        seen_fingerprints.update(paragraphs.fingerprint(chunk) for chunk in chunks)
        for chunk_index, chunk in enumerate(chunks[:MAX_UNITS_PER_ASSET], start=1):
            # 段落级增量：内容与上次完全一致的片段直接复用旧单元。
            # 不重建单元意味着 ID 稳定、已确认的状态不丢、大模型也不用再调一遍。
            chunk_fingerprint = paragraphs.fingerprint(chunk)
            prior = index.get(chunk_fingerprint)
            if prior is not None:
                kept = paragraphs.current_unit(session, prior)
                if kept is not None and kept.batch_id != batch.id:
                    prior.last_seen_at = utcnow()
                    reused.append(kept)
                    continue
            # 标题单独存 title，正文里不再重复标题行，避免预览和交付时出现两遍标题。
            body = _strip_headings(chunk) or chunk
            # 类型与主题仍按“标题 + 正文”判断，标题里的信号往往最强。
            # 转写片段没有标题这一层信息，用第一句话截断做标题比「取正文第一行 80 字」好读。
            candidate = section.title if section.asr else _title_for_chunk(chunk, section.title)
            title = _dedupe_title(candidate, used_titles)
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
            if section.ocr:
                # 让下游知道这段是识别出来的：排查错字时优先看这些单元。
                # 引擎要分开记：本地逐行识别与云端版面重排的正文可信度不是一回事。
                metadata["ocr"] = {
                    "engine": section.ocr_engine,
                    "mean_confidence": (
                        round(section.ocr_confidence, 3)
                        if section.ocr_confidence is not None
                        else None
                    ),
                    "locator": section.locator,
                }
            if section.asr:
                # 同理：转写内容允许听错，交付后要能一眼看出这段来自录音的哪一秒。
                metadata["asr"] = {**section.asr, "locator": section.locator}
            if section.vision:
                # 视觉模型对整幅图的理解。描述是模型生成的，必须随单元带着模型名，
                # 让「这句话是谁说的」永远可以追溯。
                metadata["vision"] = {**section.vision, "locator": section.locator}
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
            if target:
                paragraphs.record_chunk(
                    session,
                    feed_id=target[0],
                    relative_path=target[1],
                    chunk_fingerprint=chunk_fingerprint,
                    title=title,
                    locator=f"{section.locator} / 片段 {chunk_index}",
                    char_count=len(chunk),
                    unit_id=unit.id,
                    batch_id=batch.id,
                )

            # 短内容检查只针对文字资料：识别出来的画面标题、讲解片段本来就短，
            # 按「内容过短」报警只会把待确认列表塞满噪音。识别质量另有低置信度检查。
            if not section.ocr and not section.asr and _is_stub_chunk(chunk):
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

            # 纯视觉描述的单元（图里捞不出文字、正文就是模型写的描述）必须人工确认：
            # 它是整个管线里唯一「正文来自模型生成」的特例，交付前要有人看过。
            if section.vision and not section.ocr and not section.asr:
                _open_issue(
                    session,
                    batch,
                    asset_id=asset.id,
                    unit_id=unit.id,
                    severity="warning",
                    code="vision_description",
                    title="画面理解内容待确认",
                    detail=(
                        "图片里没有识别到文字，这段正文是视觉模型对画面的描述"
                        f"（模型：{section.vision.get('model')}）。"
                        "描述可能与实际图形有出入，交付前请核对。"
                    ),
                    suggestion="对照原图核对描述，确认无误后标记已读；不准确的片段应忽略。",
                )
                issue_count += 1

    # 走到这里说明抽取成功了，才谈得上「哪段消失」。抽取失败时整批段落保持原状，
    # 否则一份临时读不出来的文件会把上次的全部知识判成失效。
    superseded = (
        paragraphs.supersede_unseen(session, index, seen_fingerprints) if index else []
    )

    if not asset_units:
        if reused:
            # 内容其实没动（只改了排版、空行或行尾空格）：这不是错误，
            # 也不能像「没生成知识单元」那样报警 —— 人看到会以为资料丢了。
            asset.status = "unchanged"
            asset.error_message = None
            asset.unit_count = 0
            return AssetResult(
                created=0, issues=issue_count, reused=reused, superseded=superseded
            )
        asset.status = "needs_attention"
        asset.error_message = "未生成知识单元"
        detail = (
            f"文件里只识别到 {skipped_noise} 段页眉页脚，没有可交付的正文。"
            if skipped_noise
            else "文件中没有足够的内容用于生成知识片段。"
        )
        _add_asset_issue(
            session,
            batch,
            asset,
            severity="error",
            title="未生成知识单元",
            detail=detail,
        )
        return AssetResult(
            created=0, issues=issue_count + 1, reused=reused, superseded=superseded
        )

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
    return AssetResult(
        created=len(asset_units), issues=issue_count, reused=reused, superseded=superseded
    )


def _append_incremental_note(
    batch: Batch, reused: list[KnowledgeUnit], superseded: list[KnowledgeUnit]
) -> None:
    """把段落级增量做了什么写进处理记录。

    界面上只显示「知识片段 3 个」，人看到会以为这份资料就三段 —— 得说明另外
    有多少段是直接沿用的旧内容、有多少段被这次的内容取代了。
    """
    parts: list[str] = []
    if reused:
        parts.append(f"{len(reused)} 段内容与上次一致，直接沿用已有片段，未重复抽取")
    if superseded:
        parts.append(f"{len(superseded)} 段旧内容已被本次更新取代，保留在原批次并不再导入知识库")
    if not parts:
        return
    note = "，".join(parts) + "。"
    batch.engine_note = f"{batch.engine_note}；{note}" if batch.engine_note else note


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
    *,
    job_id: str | None = None,
) -> None:
    """跑完整条处理管线。

    `job_id` 非空时把进度写到任务上，界面才能显示"还在动"。
    批次级的意外异常会被记到任务上并重新抛出，交给队列决定是否重试 ——
    静默吞掉异常会让批次永远停在 processing。
    """
    session = session_factory()
    try:
        batch = session.get(Batch, batch_id)
        if not batch:
            raise JobFatalError("批次不存在，可能已被删除")
        batch.status = "processing"
        batch.error_message = None
        batch.engine_note = None
        report_progress(session, job_id, progress=2, stage="parsing")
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
        created_units: list[KnowledgeUnit] = []
        reused_units: list[KnowledgeUnit] = []
        superseded_units: list[KnowledgeUnit] = []
        total = len(assets) or 1
        for index, asset in enumerate(assets, start=1):
            result = _process_asset(session, batch, asset, settings or get_settings())
            session.flush()
            created_units.extend(
                session.scalars(
                    select(KnowledgeUnit)
                    .where(KnowledgeUnit.asset_id == asset.id)
                    .order_by(KnowledgeUnit.position)
                )
            )
            reused_units.extend(result.reused)
            superseded_units.extend(result.superseded)
            # 逐个文件提交，让界面能按文件推进度，而不是一直停在 2%。
            report_progress(
                session,
                job_id,
                progress=2 + int(68 * index / total),
                stage="parsing",
            )
            session.commit()

        session.flush()
        report_progress(session, job_id, progress=75, stage="enriching")
        session.commit()

        # 大模型只处理本次真正变化的片段：没变的段落上一轮已经确认过，没必要再调一次。
        batch.reused_units = len(reused_units)
        batch.stale_units = len(superseded_units)
        pairs = _run_enrichment(session, batch, created_units, settings or get_settings())
        _build_relations(
            session,
            batch,
            [*created_units, *reused_units],
            skip_pairs=pairs,
            fresh_ids={unit.id for unit in created_units},
        )
        _append_incremental_note(batch, reused_units, superseded_units)
        _refresh_batch_counts(session, batch)
        batch.status = "pending_review" if batch.open_issues else "ready"
        batch.updated_at = utcnow()
        report_progress(session, job_id, progress=98, stage="finalizing")
        session.commit()
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        batch = session.get(Batch, batch_id)
        if batch:
            batch.status = "failed"
            batch.error_message = f"处理任务失败：{exc}"
            batch.updated_at = utcnow()
            session.commit()
        raise
    finally:
        session.close()
