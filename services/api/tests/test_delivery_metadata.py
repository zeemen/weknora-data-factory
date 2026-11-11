"""交付元数据真上行 + 单元级属性聚合。

历史缺口：``DeliveryDocument.metadata`` 早已构造却从未发送，WeKnora 只收到标题/正文；
且 external_id 只停留在交付级，无法把「哪条知识」对应回「哪个单元」。
另外锁死 WeKnora 的 summary_enabled 必须显式关掉（省略即 true，会多出模型写的摘要 chunk）。
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.api.batches import _aggregate_unit_metadata
from app.config import Settings
from app.integrations.weknora import DeliveryDocument, DeliveryPayload, WeKnoraAdapter
from app.models import KnowledgeUnit


def _live_settings(**overrides: object) -> Settings:
    base = dict(
        app_env="test",
        database_url="sqlite://",
        weknora_base_url="https://weknora.example.com",
        weknora_api_key="test-key",
        weknora_mock_mode=False,
        weknora_default_kb_id="kb-1",
    )
    base.update(overrides)
    return Settings(**base)


def test_adapter_sends_metadata_to_weknora(monkeypatch: pytest.MonkeyPatch) -> None:
    """live 模式下必须把文档 metadata（属性/来源定位/单元聚合）真的上送，不能只发标题正文。"""
    captured: dict[str, object] = {}

    class FakeResponse:
        status_code = 200

        def json(self) -> dict:
            return {"data": {"id": "know-123"}}

    class FakeClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *args: object) -> bool:
            return False

        async def post(self, url: str, *, headers=None, json=None) -> FakeResponse:
            captured["url"] = url
            captured["json"] = json
            return FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    adapter = WeKnoraAdapter(_live_settings())
    assert not adapter.should_mock

    documents = [
        DeliveryDocument(
            title="勾股定理",
            content="直角三角形两直角边平方和等于斜边平方。",
            metadata={
                "subject": "数学",
                "units": [{"id": "u1", "source_locator": "第1页"}],
                "attributes": {"grade": "初二"},
            },
        )
    ]
    outcome = asyncio.run(
        adapter.deliver(DeliveryPayload(knowledge_base_id="kb-1", documents=documents))
    )

    assert outcome.status == "completed"
    assert outcome.external_ids == ["know-123"]
    body = captured["json"]
    assert body["title"] == "勾股定理"
    assert body["metadata"] == documents[0].metadata


def test_adapter_skips_empty_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    """没有 metadata 时不应凭空塞字段，保持向后兼容。"""
    captured: dict[str, object] = {}

    class FakeResponse:
        status_code = 200

        def json(self) -> dict:
            return {"data": {"id": "know-1"}}

    class FakeClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *args: object) -> bool:
            return False

        async def post(self, url: str, *, headers=None, json=None) -> FakeResponse:
            captured["json"] = json
            return FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    adapter = WeKnoraAdapter(_live_settings())
    documents = [DeliveryDocument(title="t", content="c")]
    asyncio.run(
        adapter.deliver(DeliveryPayload(knowledge_base_id="kb-1", documents=documents))
    )
    assert "metadata" not in captured["json"]


def test_adapter_disables_summary_generation(monkeypatch: pytest.MonkeyPatch) -> None:
    """每次 live 导入都必须显式关掉摘要生成，与有没有 metadata 无关。

    WeKnora 省略 process_config.summary_enabled 即为 true，会用 LLM 写一段摘要
    并当成可检索 chunk 入库；那段模型生成的文字会以下游「资料」的身份进 prompt。
    Ai旅伴 supply-chain-contract.md 第一节把这个列为中台必须接的硬约束。
    """
    captured: dict[str, object] = {}

    class FakeResponse:
        status_code = 200

        def json(self) -> dict:
            return {"data": {"id": "know-1"}}

    class FakeClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *args: object) -> bool:
            return False

        async def post(self, url: str, *, headers=None, json=None) -> FakeResponse:
            captured["json"] = json
            return FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    adapter = WeKnoraAdapter(_live_settings())
    asyncio.run(
        adapter.deliver(
            DeliveryPayload(
                knowledge_base_id="kb-1",
                documents=[DeliveryDocument(title="t", content="c")],
            )
        )
    )
    assert captured["json"]["process_config"] == {"summary_enabled": False}


def test_aggregate_unit_metadata_pulls_detected_attributes() -> None:
    """把多个单元的模型推断属性/主题/实体聚合成文档级元数据，供 Agent 侧过滤。"""
    unit_a = KnowledgeUnit(
        id="u1",
        batch_id="b",
        asset_id="a",
        title="勾股定理",
        content="直角三角形……",
        source_locator="第1页",
        metadata_json={
            "detected_attributes_llm": {"subject": "数学", "grade": "初二"},
            "topics": ["勾股定理"],
            "entities": {"勾股": "theorem"},
        },
    )
    unit_b = KnowledgeUnit(
        id="u2",
        batch_id="b",
        asset_id="a",
        title="勾股数",
        content="满足 a²+b²=c² 的整数。",
        source_locator="第2页",
        metadata_json={
            "detected_attributes_llm": {"subject": "数学", "grade": "初三"},
            "topics": ["勾股数"],
            "entities": {"勾股": "theorem"},
        },
    )

    agg = _aggregate_unit_metadata([unit_a, unit_b])

    # subject 两个单元都判为「数学」，应稳定聚合出来。
    assert agg["attributes"]["subject"] == "数学"
    assert agg["attributes"]["grade"] in {"初二", "初三"}
    assert "勾股定理" in agg["topics"] and "勾股数" in agg["topics"]
    assert agg["entities"]["勾股"] == "theorem"
