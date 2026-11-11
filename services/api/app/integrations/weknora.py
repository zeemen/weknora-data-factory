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
                # 正文 + 属性元数据 + 来源定位（memory 约定的交付契约）。
                # metadata 走 WeKnora 的通用元数据字段；若目标库版本不接受未知字段，
                # 部署时对照真实接口把这里收敛成它认得的字段名即可，不影响主链路。
                body = {
                    "title": document.title,
                    "content": document.content,
                    "status": "publish",
                    "channel": "api",
                    # WeKnora 的 summary_enabled 省略即为 true：它会用 LLM 写一段摘要，
                    # 并把摘要当成一条可检索 chunk 存进库。那段文字是模型生成的，
                    # 却以「资料」身份进 prompt，会击穿下游的 must_cite 证据纪律
                    # （见 Ai旅伴 content/supply-chain-contract.md 第一节）。
                    # 这一项不读知识库配置，只能每次请求显式带，不能省。
                    "process_config": {"summary_enabled": False},
                }
                if document.metadata:
                    body["metadata"] = document.metadata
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

    async def revoke(self, *, knowledge_base_id: str, external_ids: list[str]) -> DeliveryOutcome:
        """把已导入的内容从目标知识库撤回。

        删除接口在不同 WeKnora 版本上路径不完全一样，所以路径做成配置项
        （WEKNORA_DELETE_PATH），部署时对着自己的版本核一次，别猜。
        """
        if self.should_mock:
            await asyncio.sleep(0.15)
            return DeliveryOutcome(
                mode="mock",
                status="completed",
                message=f"演示模式已撤回 {len(external_ids)} 份知识内容，未影响真实 WeKnora。",
            )

        if not external_ids:
            return DeliveryOutcome(
                mode="live",
                status="failed",
                message="这次交付没有记录外部知识 ID（可能是导入未返回 ID），无法定位要撤销的内容，请在 WeKnora 侧人工删除。",
            )

        headers = {"X-API-Key": self.settings.weknora_api_key}
        failed: list[str] = []
        async with httpx.AsyncClient(timeout=60) as client:
            for knowledge_id in external_ids:
                path = self.settings.weknora_delete_path.format(
                    kb_id=knowledge_base_id, knowledge_id=knowledge_id
                )
                response = await client.delete(
                    f"{self.settings.weknora_base_url.rstrip('/')}{path}", headers=headers
                )
                if response.status_code >= 400:
                    failed.append(f"{knowledge_id}（HTTP {response.status_code}）")

        if failed:
            return DeliveryOutcome(
                mode="live",
                status="failed",
                message="以下内容未能撤回，请在 WeKnora 侧人工删除：" + "、".join(failed),
            )
        return DeliveryOutcome(
            mode="live",
            status="completed",
            message=f"已从 WeKnora 撤回 {len(external_ids)} 份知识内容。",
        )
