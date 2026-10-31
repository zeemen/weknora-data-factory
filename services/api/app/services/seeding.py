"""为演示工作区预置一批“已经处理好”的资料。

目的很直接：点“用演示账号体验”之后，用户看到的是一个走完流程的批次，
而不是一张空表——他能立刻看懂这个工具产出什么。
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.catalog import find_chain, find_industry, find_purpose
from app.config import Settings
from app.models import Batch, SourceAsset

logger = logging.getLogger(__name__)

EDUCATION_SAMPLE = """# 勾股定理

勾股定理是初中数学的核心知识点：直角三角形两条直角边的平方和等于斜边的平方。
若两条直角边为 a、b，斜边为 c，则 a² + b² = c²。

## 典型例题

已知直角三角形的两条直角边分别为 3 和 4，求斜边长度。代入公式得 c² = 9 + 16 = 25，所以斜边为 5。

## 易错点

计算时要先确认哪一条边是斜边，避免把直角边和斜边混淆；题目给出斜边求直角边时，需要开方后检验取值是否合理。
"""

TOURISM_SAMPLE = """# 青瓷莲花尊

这件青瓷莲花尊出土于南京，是六朝时期瓷器工艺的代表作，器身以莲瓣为饰，
体现了佛教艺术与江南本土审美的融合，常被用来讲解六朝时期的对外交流。

# 竹林七贤砖画

砖画表现魏晋时期文人的风貌与生活场景，与六朝文化密切相关，
是南京博物院最具代表性的藏品之一，可与同期画像砖对照讲解。

# 开放时间与预约

每周二至周日 9:00-17:00 开放，周一闭馆；需提前在官方渠道实名预约，团队参观请提前三个工作日申请。
"""


def _write_sample(settings: Settings, batch_id: str, filename: str, content: str) -> tuple[Path, str]:
    directory = settings.upload_dir / batch_id
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    data = content.encode("utf-8")
    path.write_bytes(data)
    return path, hashlib.sha256(data).hexdigest()


def _create_batch(
    session: Session,
    *,
    workspace_id: str,
    name: str,
    industry_code: str,
    chain_code: str,
    enterprise_id: str,
    purpose_code: str,
    attributes: dict,
) -> Batch:
    industry = find_industry(industry_code)
    chain = find_chain(industry_code, chain_code)
    purpose = find_purpose(purpose_code)
    batch = Batch(
        workspace_id=workspace_id,
        name=name,
        scope_type="chain",
        industry_code=industry["code"],
        industry_name=industry["name"],
        chain_code=chain["code"],
        chain_name=chain["name"],
        enterprise_id=enterprise_id,
        enterprise_name="示例企业",
        purpose=purpose["code"],
        template_name=purpose["template_name"],
        attributes=attributes,
        status="draft",
    )
    session.add(batch)
    session.flush()
    return batch


def seed_demo_workspace(session_factory: sessionmaker, settings: Settings, workspace_id: str) -> int:
    with session_factory() as session:
        existing = session.scalar(
            select(Batch.id).where(Batch.workspace_id == workspace_id).limit(1)
        )
        if existing:
            return 0

        batches: list[tuple[Batch, str, str]] = []

        education = _create_batch(
            session,
            workspace_id=workspace_id,
            name="八年级数学 · 勾股定理",
            industry_code="education",
            chain_code="basic-content",
            enterprise_id="demo-education",
            purpose_code="education_tutoring",
            attributes={
                "province": "江苏",
                "grade": "初二",
                "subject": "数学",
                "publisher": "江苏凤凰教育出版社",
                "edition": "2025 版",
                "semester": "上册",
            },
        )
        batches.append((education, "勾股定理示例.md", EDUCATION_SAMPLE))

        tourism = _create_batch(
            session,
            workspace_id=workspace_id,
            name="南京博物院 · 六朝文物讲解",
            industry_code="tourism",
            chain_code="museum-curation",
            enterprise_id="demo-tourism",
            purpose_code="tourism_guide",
            attributes={
                "venue_type": "博物馆",
                "venue_name": "南京博物院",
                "region": "南京",
                "culture_theme": "六朝文化",
            },
        )
        batches.append((tourism, "六朝文物示例.md", TOURISM_SAMPLE))

        for batch, filename, content in batches:
            path, digest = _write_sample(settings, batch.id, filename, content)
            session.add(
                SourceAsset(
                    batch_id=batch.id,
                    filename=filename,
                    stored_path=str(path),
                    mime_type="text/markdown",
                    size_bytes=path.stat().st_size,
                    sha256=digest,
                    status="uploaded",
                )
            )
        session.commit()
        batch_ids = [batch.id for batch, _, _ in batches]

    # 处理放在提交之后，让 process_batch 看到已经落库的批次和资料。
    from app.services.processing import process_batch

    for batch_id in batch_ids:
        try:
            process_batch(session_factory, batch_id)
        except Exception:  # noqa: BLE001
            logger.exception("预置示例批次处理失败：%s", batch_id)
    return len(batch_ids)
