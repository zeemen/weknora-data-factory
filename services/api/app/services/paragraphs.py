"""段落级增量：按内容指纹判断「哪一段变了」，没变的段落直接复用旧知识单元。

文件级 sha256 只能回答「文件变没变」，回答不了「哪一段变」。教材改一个
错别字就让整章重新抽取，大模型的调用成本和人工复核量都按整章翻倍，
而已确认过的片段还会被换成一批新的、没人看过的版本。

所以处理管线在切分出片段之后、生成单元之前，逐段算一次指纹：
- 上次见过、内容一致 → 不生成新单元，旧单元原地复用（单元 ID 稳定，
  已确认的状态不丢，大模型也不用再调一遍）；
- 上次没见过 → 走原有流程生成新单元，并记下指纹；
- 上次有、这次没有 → 旧单元标记 superseded（不删，人还能追溯）。

指纹按「归一化正文」计算：空行数量、行尾空白、全半角空格的差异不算
内容变化，避免换了个排版工具就全部重算一遍。
"""

from __future__ import annotations

import hashlib
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import KnowledgeUnit, SourceAsset, SourceFile, SourceParagraph, utcnow

# 连续空白（含全角空格、制表符）压成一个半角空格；整行空白丢弃。
_BLANK_RUN = re.compile(r"[ \t\u3000]+")


def normalize(text: str) -> str:
    lines = [_BLANK_RUN.sub(" ", line.strip()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def fingerprint(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


def load_index(session: Session, feed_id: str, relative_path: str) -> dict[str, SourceParagraph]:
    """取一个源文件的全部段落指纹（含已失效的：内容改回去时还要命中它）。"""
    rows = session.scalars(
        select(SourceParagraph).where(
            SourceParagraph.feed_id == feed_id,
            SourceParagraph.relative_path == relative_path,
        )
    )
    return {row.fingerprint: row for row in rows}


def current_unit(session: Session, paragraph: SourceParagraph) -> KnowledgeUnit | None:
    """指纹对应的旧单元还在不在。批处理重跑会删单元，这时指纹虽然命中也不能复用。"""
    if paragraph.unit_id is None:
        return None
    unit = session.get(KnowledgeUnit, paragraph.unit_id)
    if unit is None or unit.status == "superseded":
        return None
    return unit


def record_chunk(
    session: Session,
    *,
    feed_id: str,
    relative_path: str,
    chunk_fingerprint: str,
    title: str,
    locator: str,
    char_count: int,
    unit_id: str,
    batch_id: str,
) -> None:
    """记下（或刷新）一个段落的指纹。内容改回去时命中旧行，翻回 active 并指向新单元。"""
    row = session.scalar(
        select(SourceParagraph).where(
            SourceParagraph.feed_id == feed_id,
            SourceParagraph.relative_path == relative_path,
            SourceParagraph.fingerprint == chunk_fingerprint,
        )
    )
    now = utcnow()
    if row is None:
        session.add(
            SourceParagraph(
                feed_id=feed_id,
                relative_path=relative_path,
                fingerprint=chunk_fingerprint,
                title=title,
                locator=locator,
                char_count=char_count,
                unit_id=unit_id,
                batch_id=batch_id,
                state="active",
                first_seen_at=now,
                last_seen_at=now,
            )
        )
        return
    row.title = title
    row.locator = locator
    row.char_count = char_count
    row.unit_id = unit_id
    row.batch_id = batch_id
    row.state = "active"
    row.last_seen_at = now


def supersede_unseen(
    session: Session, index: dict[str, SourceParagraph], seen: set[str]
) -> list[KnowledgeUnit]:
    """把这次没见到的段落标记为已失效，返回被取代的旧单元。

    只标记、不删除：旧内容可能已经被 Agent 引用过，删不删是人的决定。
    """
    superseded: list[KnowledgeUnit] = []
    for chunk_fingerprint, row in index.items():
        if chunk_fingerprint in seen or row.state != "active":
            continue
        row.state = "superseded"
        row.last_seen_at = utcnow()
        if row.unit_id:
            unit = session.get(KnowledgeUnit, row.unit_id)
            if unit is not None and unit.status != "superseded":
                unit.status = "superseded"
                superseded.append(unit)
    return superseded


def tracking_target(
    session: Session, batch_feed_id: str | None, asset: SourceAsset
) -> tuple[str, str] | None:
    """判断这份资料要不要做段落级增量。

    只有「数据源同步来的、且就是数据源当前记录的那个版本」才做：
    - 手动上传的资料没有 feed，无从比对；
    - 源里已消失的文件按约定只标记不处理知识，不能顺手把段落全部判失效；
    - 重跑历史批次（数据源已经前进到新版本）同样不碰段落表 ——
      否则用旧内容重跑一遍，会把新版本的单元全部错标成「已取代」。
    """
    if not batch_feed_id or not asset.relative_path:
        return None
    record = session.scalar(
        select(SourceFile).where(
            SourceFile.feed_id == batch_feed_id,
            SourceFile.relative_path == asset.relative_path,
        )
    )
    if record is None or record.state != "active":
        return None
    if record.sha256 != asset.sha256:
        return None
    return batch_feed_id, asset.relative_path
