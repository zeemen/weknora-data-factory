from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import Settings


@dataclass(slots=True)
class DeliveryDocument:
    title: str
    content: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class DeliveryPayload:
    knowledge_base_id: str
    documents: list[DeliveryDocument]


@dataclass(slots=True)
class DeliveryOutcome:
    mode: str
    status: str
    message: str
    external_ids: list[str] = field(default_factory=list)


class WeKnoraAdapter:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.configured = bool(settings.weknora_base_url and settings.weknora_api_key)

    @property
    def should_mock(self) -> bool:
        return self.settings.weknora_mock_mode or not self.configured

    async def deliver(self, payload: DeliveryPayload) -> DeliveryOutcome:
        if self.should_mock:
            await asyncio.sleep(0.25)
            return DeliveryOutcome(
                mode="mock",
                status="completed",
                message="演示模式已完成导入。处理结果和交付记录均已保留，未写入真实 WeKnora。",
                external_ids=[f"mock-{uuid.uuid4().hex[:12]}" for _ in payload.documents],
            )

        if not self.configured:
            return DeliveryOutcome(
                mode="live",
                status="failed",
                message="尚未配置 WeKnora 地址、API Key 或目标知识库。",
            )

        endpoint = (
            f"{self.settings.weknora_base_url.rstrip('/')}/api/v1/knowledge-bases/"
            f"{payload.knowledge_base_id}/knowledge/manual"
        )
        headers = {
            "X-API-Key": self.settings.weknora_api_key,
            "Content-Type": "application/json",
        }
        external_ids: list[str] = []
        async with httpx.AsyncClient(timeout=60) as client:
            for document in payload.documents:
                body = {
                    "title": document.title,
                    "content": document.content,
                    "status": "publish",
                    "channel": "api",
                }
                response = await client.post(endpoint, headers=headers, json=body)
                if response.status_code >= 400:
                    return DeliveryOutcome(
                        mode="live",
                        status="failed",
                        message=f"WeKnora 导入失败（HTTP {response.status_code}）：{response.text[:300]}",
                        external_ids=external_ids,
                    )
                try:
                    data = response.json()
                except ValueError:
                    data = {}
                record = data.get("data") if isinstance(data.get("data"), dict) else data
                external_id = record.get("id") or record.get("knowledge_id")
                if external_id:
                    external_ids.append(str(external_id))

        return DeliveryOutcome(
            mode="live",
            status="completed",
            message=f"已向 WeKnora 导入 {len(payload.documents)} 份知识内容。",
            external_ids=external_ids,
        )
