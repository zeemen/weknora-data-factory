from __future__ import annotations

import json
import re

import httpx
import pytest

from app.config import Settings
from app.integrations.llm import LLMClient, LLMError, extract_json
from app.services import processing

EDUCATION_ATTRIBUTES = {
    "province": "江苏",
    "grade": "八年级",
    "subject": "数学",
    "publisher": "江苏凤凰教育出版社",
    "edition": "2025 版",
    "semester": "上册",
}

SAMPLE_MARKDOWN = """# 勾股定理

勾股定理是初中数学的重要知识点。直角三角形两条直角边的平方和等于斜边的平方。

## 典型例题

已知直角三角形的两条直角边分别为 3 和 4，求斜边长度。根据勾股定理，斜边为 5。

## 易错点

计算时需要注意先确认哪一条边是斜边，避免把直角边和斜边混淆。
"""

TOURISM_MARKDOWN = """# 竹林七贤与荣启期砖画

南京博物院藏南朝砖画，1960 年出土于南京西善桥宫山墓。画面分为八个人物，衣纹线条清秀。

# 青瓷莲花尊

南朝青瓷酒器，出土于南京灵山南朝墓。器身饰有莲瓣纹，反映六朝的佛教信仰。
"""


def llm_settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "llm_enabled": True,
            "llm_base_url": "http://model.test/v1",
            "llm_api_key": "test-key",
            "llm_model": "test-model",
            "llm_units_per_call": 4,
        }
    )


def create_batch(client, attributes=None, purpose="education_tutoring"):
    response = client.post(
        "/api/v1/batches",
        json={
            "name": "大模型抽取测试",
            "scope_type": "chain",
            "industry_code": "education" if purpose == "education_tutoring" else "tourism",
            "chain_code": "basic-content" if purpose == "education_tutoring" else "museum-curation",
            "enterprise_id": "demo-education" if purpose == "education_tutoring" else "demo-tourism",
            "purpose": purpose,
            "attributes": EDUCATION_ATTRIBUTES if attributes is None else attributes,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def upload(client, batch_id, content=SAMPLE_MARKDOWN, filename="资料.md"):
    response = client.post(
        f"/api/v1/batches/{batch_id}/assets",
        files=[("files", (filename, content.encode("utf-8"), "text/markdown"))],
    )
    assert response.status_code == 200, response.text
    return response.json()


def chat_reply(payload: dict, *, model: str = "test-model") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": model,
            "usage": {"prompt_tokens": 10, "completion_tokens": 20},
            "choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}],
        },
    )


def unit_refs(body: dict) -> list[str]:
    user = body["messages"][1]["content"]
    return re.findall(r"--- (u\d+) ---", user)


def stub_handler(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    refs = unit_refs(body)
    if refs:
        units = [
            {
                "id": ref,
                "unit_type": "knowledge_point",
                "title": f"模型标题{index}",
                "summary": f"这是第 {index} 个片段能回答的问题。",
                "topics": ["勾股定理", "数形结合"],
                "entities": {"subject": "数学", "grade": "八年级"},
                "attributes": {"grade": "八年级", "publisher": "苏教版"},
                "confidence": 88,
                "issues": (
                    [
                        {
                            "severity": "warning",
                            "title": "缺少教材版本",
                            "detail": "片段没有写明适用年级的教材版本。",
                            "suggestion": "补充教材版本后再交付。",
                        }
                    ]
                    if index == 1
                    else []
                ),
            }
            for index, ref in enumerate(refs, start=1)
        ]
        return chat_reply({"units": units})

    return chat_reply(
        {
            "relations": [
                {
                    "source": "u1",
                    "target": "u2",
                    "type": "prerequisite",
                    "label": "先掌握定理再看例题",
                    "evidence_source": "直角三角形两条直角边的平方和等于斜边的平方。",
                    "evidence_target": "根据勾股定理，斜边为 5。",
                    "confidence": 76,
                },
                {
                    # 证据不在原文里，必须被降权并替换成原文摘录。
                    "source": "u1",
                    "target": "u3",
                    "type": "contrast",
                    "label": "易错点对比",
                    "evidence_source": "原文里根本没有这句话。",
                    "evidence_target": "避免把直角边和斜边混淆。",
                    "confidence": 90,
                },
                {"source": "u1", "target": "u1", "type": "extension", "label": "自环"},
                {"source": "u9", "target": "u2", "type": "extension", "label": "不存在的片段"},
            ]
        }
    )


def test_extract_json_tolerates_code_fence_and_prose():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('结果如下：{"units": []} 以上') == {"units": []}
    assert extract_json("[1, 2, 3]") == [1, 2, 3]
    with pytest.raises(LLMError):
        extract_json("模型今天不想输出 JSON")


def test_client_retries_and_parses(settings):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(503, text="busy")
        return chat_reply({"units": [{"id": "u1"}]})

    client = LLMClient(settings.model_copy(update={
        "llm_base_url": "http://model.test/v1",
        "llm_model": "test-model",
    }), transport=httpx.MockTransport(handler))
    reply = client.complete_json(system="s", user="u", max_tokens=10)
    assert reply.data == {"units": [{"id": "u1"}]}
    assert len(calls) == 2


def test_client_fails_fast_on_auth_error(settings):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="bad key")

    client = LLMClient(settings.model_copy(update={
        "llm_base_url": "http://model.test/v1",
        "llm_model": "test-model",
    }), transport=httpx.MockTransport(handler))
    with pytest.raises(LLMError):
        client.complete_json(system="s", user="u", max_tokens=10)


def test_capabilities_report_rules_when_llm_disabled(client):
    payload = client.get("/api/v1/meta/capabilities").json()
    assert payload["extractor"]["engine"] == "rules"
    assert payload["extractor"]["enabled"] is False
    assert payload["extractor"]["hint"]


def test_batch_is_enriched_by_model(client, app, settings, monkeypatch):
    batch = create_batch(client)
    upload(client, batch["id"])

    llm_client = LLMClient(
        llm_settings(settings), transport=httpx.MockTransport(stub_handler)
    )
    monkeypatch.setattr(processing, "build_client", lambda _: llm_client)
    processing.process_batch(app.state.session_factory, batch["id"], llm_settings(settings))

    detail = client.get(f"/api/v1/batches/{batch['id']}").json()
    assert detail["status"] == "pending_review"
    assert detail["engine"] == "llm"
    assert detail["engine_model"] == "test-model"

    titles = [unit["title"] for unit in detail["units"]]
    assert any(title.startswith("模型标题") for title in titles)
    enriched = [unit for unit in detail["units"] if unit["metadata_json"].get("summary")]
    assert enriched, "模型给的摘要应该写进 metadata"
    assert enriched[0]["metadata_json"]["pipeline_version"] == "llm-0.1"
    assert enriched[0]["metadata_json"]["title_rule"], "被改写的标题要留下规则原标题"
    assert enriched[0]["confidence"] == 88

    codes = {issue["code"] for issue in detail["issues"]}
    assert "llm_review" in codes

    relations = {item["relation_type"]: item for item in detail["relations"]}
    assert "prerequisite" in relations
    assert relations["prerequisite"]["confidence"] == 76
    contrast = relations["contrast"]
    assert contrast["confidence"] < 76, "证据对不上原文的关系要降权"
    assert "原文里根本没有这句话" not in contrast["evidence_source"]
    assert len(detail["relations"]) == 2, "自环和不存在的片段必须被丢弃"


def test_model_suggests_missing_classification(client, app, settings, monkeypatch):
    batch = create_batch(client, attributes={"subject": "数学"})
    upload(client, batch["id"])

    llm_client = LLMClient(
        llm_settings(settings), transport=httpx.MockTransport(stub_handler)
    )
    monkeypatch.setattr(processing, "build_client", lambda _: llm_client)
    processing.process_batch(app.state.session_factory, batch["id"], llm_settings(settings))

    detail = client.get(f"/api/v1/batches/{batch['id']}").json()
    suggestions = {
        issue["title"]: issue for issue in detail["issues"] if issue["code"] == "suggested_attribute"
    }
    # 模型读出「八年级」要归一成目录值「初二」，否则建议对不上属性选项。
    assert "模型判断年级为「初二」" in suggestions
    # 苏教版要归一成「江苏凤凰教育出版社」，否则分类属性对不上教材目录。
    assert "模型判断出版社为「江苏凤凰教育出版社」" in suggestions
    # 只建议、不直接改批次属性。
    refreshed = client.get(f"/api/v1/batches/{batch['id']}").json()
    assert refreshed["attributes"].get("grade") is None


def test_processing_falls_back_when_model_keeps_failing(client, app, settings, monkeypatch):
    batch = create_batch(client)
    upload(client, batch["id"])

    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="upstream error")

    llm_client = LLMClient(
        llm_settings(settings), transport=httpx.MockTransport(failing)
    )
    monkeypatch.setattr(processing, "build_client", lambda _: llm_client)
    processing.process_batch(app.state.session_factory, batch["id"], llm_settings(settings))

    detail = client.get(f"/api/v1/batches/{batch['id']}").json()
    assert detail["status"] in {"ready", "pending_review"}
    assert detail["engine"] == "rules"
    assert detail["units"], "规则抽取的片段必须保留"
    assert "模型调用失败" in (detail["engine_note"] or "") or "没有返回可用" in (
        detail["engine_note"] or ""
    )


def test_llm_relations_replace_duplicate_rule_relations(client, app, settings, monkeypatch):
    batch = create_batch(
        client,
        purpose="tourism_guide",
        attributes={
            "venue_type": "博物馆",
            "venue_name": "南京博物院",
            "region": "南京",
            "culture_theme": "六朝文化",
        },
    )
    upload(client, batch["id"], TOURISM_MARKDOWN)

    llm_client = LLMClient(
        llm_settings(settings), transport=httpx.MockTransport(stub_handler)
    )
    monkeypatch.setattr(processing, "build_client", lambda _: llm_client)
    processing.process_batch(app.state.session_factory, batch["id"], llm_settings(settings))

    detail = client.get(f"/api/v1/batches/{batch['id']}").json()
    pairs = [
        frozenset((item["source_unit_id"], item["target_unit_id"]))
        for item in detail["relations"]
    ]
    assert len(pairs) == len(set(pairs)), "同一对片段不应该出现重复关系"
