"""旅伴 K3 交付模板：格式重组、来源保留、审校边界与接入点。

样本语料逐字取自 Ai旅伴/content/knowledge/fuzimiao/kb-dacheng.md（2026-11-10
实测切分结果），不在这里另造史实。重点锁死三件事：格式对得上、来源不丢、
中台不把「没双签」写成「已审校」。
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.services.delivery_templates import MISSING_REVIEW_LINE, render_k3_document

K3_CORPUS = """# 孔子研究院：夫子庙大成殿

知识ID：kb-dacheng
场景：fuzimiao
关联锚点：fzm_dacheng_dian
关键词：大成殿、孔子、主殿

## 来源与核对

来源：https://m.kongziyjy.org/nd.jsp?id=2847
原文定位：一、南京夫子庙的建筑布局，大成殿段
核对日期：2026-10-27
资料发布日期：未记录
审核状态：迁移待复核；不以平台解析成功代替内容审校。

## 资料摘要与适用边界

大成殿是夫子庙的主殿，与祭祀孔子的文庙功能相关。资料介绍殿内有表现孔子生平和教育思想的壁画；具体现场陈列及开放以现场说明为准。

本摘要不是对关联锚点全部事实的完整覆盖。
"""

def _unit(title: str, content: str) -> SimpleNamespace:
    return SimpleNamespace(title=title, content=content)


def _k3_units() -> list[SimpleNamespace]:
    """复现中台把一份 K3 语料切成的三个单元（实测结构）。"""
    return [
        _unit(
            "孔子研究院：夫子庙大成殿",
            "知识ID：kb-dacheng\n场景：fuzimiao\n关联锚点：fzm_dacheng_dian\n关键词：大成殿、孔子、主殿",
        ),
        _unit(
            "来源与核对",
            "来源：https://m.kongziyjy.org/nd.jsp?id=2847\n"
            "原文定位：一、南京夫子庙的建筑布局，大成殿段\n"
            "核对日期：2026-10-27\n资料发布日期：未记录\n"
            "审核状态：迁移待复核；不以平台解析成功代替内容审校。",
        ),
        _unit(
            "资料摘要与适用边界",
            "大成殿是夫子庙的主殿，与祭祀孔子的文庙功能相关。资料介绍殿内有表现孔子生平和教育思想的壁画；"
            "具体现场陈列及开放以现场说明为准。\n\n本摘要不是对关联锚点全部事实的完整覆盖。",
        ),
    ]


def test_render_k3_matches_downstream_corpus_shape() -> None:
    doc = render_k3_document(_k3_units())
    assert doc is not None
    assert doc.title == "孔子研究院：夫子庙大成殿"
    lines = doc.content.splitlines()
    assert lines[0] == "# 孔子研究院：夫子庙大成殿"
    assert "知识ID：kb-dacheng" in lines
    assert "场景：fuzimiao" in lines
    assert "关联锚点：fzm_dacheng_dian" in lines
    assert "关键词：大成殿、孔子、主殿" in lines
    assert "## 来源与核对" in lines
    assert "## 资料摘要与适用边界" in lines
    # 来源 URL、原文定位、适用边界都不能在重组中丢失。
    assert "https://m.kongziyjy.org/nd.jsp?id=2847" in doc.content
    assert "原文定位：一、南京夫子庙的建筑布局，大成殿段" in doc.content
    assert "本摘要不是对关联锚点全部事实的完整覆盖。" in doc.content
    # 中台自己附加的装配行不应混进下游语料。
    assert "> 来源：文件正文 / 片段" not in doc.content
    assert "知识归属：" not in doc.content


def test_render_k3_never_claims_approved() -> None:
    doc = render_k3_document(_k3_units())
    assert doc is not None
    # 原文的状态原样保留，不能被中台升级成「已审校」。
    assert "审核状态：迁移待复核；不以平台解析成功代替内容审校。" in doc.content
    assert "双签审校未完成" not in doc.content
    assert doc.metadata["hub_dual_sign"] == "not_performed"
    assert doc.metadata["corpus_format"] == "lban_k3"
    assert doc.metadata["scene"] == "fuzimiao"
    assert doc.metadata["knowledge_id"] == "kb-dacheng"
    assert doc.metadata["anchor_ids"] == ["fzm_dacheng_dian"]
    assert doc.metadata["keywords"] == ["大成殿", "孔子", "主殿"]
    assert doc.metadata["k3_missing_fields"] == []


def test_missing_review_line_is_filled_with_explicit_unsigned_notice() -> None:
    units = _k3_units()
    units[1] = _unit("来源与核对", "来源：https://example.com/a\n原文定位：第 2 段")
    doc = render_k3_document(units)
    assert doc is not None
    assert MISSING_REVIEW_LINE in doc.content
    assert "已审校" not in doc.content


def test_unrecognisable_structure_returns_none() -> None:
    # 缺摘要段、混入两组语料、以及完全不是 K3 的普通文字，都必须安全退回。
    assert render_k3_document(_k3_units()[:2]) is None
    assert render_k3_document(_k3_units() + _k3_units()) is None
    assert render_k3_document([_unit("普通段落", "直角三角形两直角边平方和等于斜边平方。")]) is None


class _FakeClient:
    """截住 WeKnora 请求，用来检查真正发出去的文档。"""

    captured: dict[str, object] = {}

    def __init__(self, *args: object, **kwargs: object) -> None:
        pass

    async def __aenter__(self) -> _FakeClient:
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def post(self, url: str, *, headers=None, json=None):
        type(self).captured["json"] = json
        return type(self)._response()

    @staticmethod
    def _response():
        class _Response:
            status_code = 200

            def json(self) -> dict:
                return {"data": {"id": "know-k3-1"}}

        return _Response()


def _make_batch(client: TestClient) -> str:
    response = client.post(
        "/api/v1/batches",
        json={
            "name": "夫子庙·模板验收",
            "scope_type": "industry",
            "industry_code": "tourism",
            "chain_code": "scenic-guide",
            "purpose": "tourism_guide",
            "attributes": {
                "venue_type": "5A 景区",
                "venue_name": "南京夫子庙（夫子庙-秦淮风光带）",
                "region": "南京",
                "culture_theme": "科举文化、六朝文化、儒家礼制",
            },
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _upload_and_process(client: TestClient, batch_id: str) -> None:
    response = client.post(
        f"/api/v1/batches/{batch_id}/assets",
        files=[("files", ("kb-dacheng.md", K3_CORPUS.encode("utf-8"), "text/markdown"))],
    )
    assert response.status_code == 200, response.text
    response = client.post(f"/api/v1/batches/{batch_id}/process")
    assert response.status_code in (200, 202), response.text


def _deliver_capture(client: TestClient, batch_id: str) -> dict:
    response = client.post(
        f"/api/v1/batches/{batch_id}/deliveries",
        json={"kb_id": "kb-demo", "kb_name": "演示 · AI旅伴·夫子庙·草稿"},
    )
    assert response.status_code == 201, response.text
    body = _FakeClient.captured["json"]
    assert isinstance(body, dict)
    return body


def _enable_live_capture(app, monkeypatch: pytest.MonkeyPatch, template: str) -> None:
    """mock 模式不发请求，改成 live + 假客户端才能看到真正上送的文档。"""
    monkeypatch.setattr(app.state.settings, "delivery_template", template)
    monkeypatch.setattr(app.state.settings, "weknora_mock_mode", False)
    monkeypatch.setattr(app.state.settings, "weknora_base_url", "https://weknora.example.com")
    monkeypatch.setattr(app.state.settings, "weknora_api_key", "test-key")
    _FakeClient.captured = {}
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)


def test_delivery_uses_k3_template_when_configured(client: TestClient, app, monkeypatch) -> None:
    _enable_live_capture(app, monkeypatch, "lban_k3")
    batch_id = _make_batch(client)
    _upload_and_process(client, batch_id)
    body = _deliver_capture(client, batch_id)

    assert body["title"] == "孔子研究院：夫子庙大成殿"
    assert "知识ID：kb-dacheng" in body["content"]
    assert "## 来源与核对" in body["content"]
    assert "> 来源：文件正文 / 片段" not in body["content"]
    assert body["metadata"]["corpus_format"] == "lban_k3"
    assert body["metadata"]["hub_dual_sign"] == "not_performed"
    # 与契约 #3 同一处校验：真导入必须显式关掉摘要生成。
    assert body["process_config"] == {"summary_enabled": False}


def test_default_template_is_unchanged(client: TestClient, app, monkeypatch) -> None:
    """默认 generic 行为必须原样保留，切模板是可选能力而不是新默认值。"""
    _enable_live_capture(app, monkeypatch, "generic")
    batch_id = _make_batch(client)
    _upload_and_process(client, batch_id)
    body = _deliver_capture(client, batch_id)

    assert body["title"] == "夫子庙·模板验收 · kb-dacheng.md"
    assert "> 来源：文件正文 / 片段 1" in body["content"]
    assert "corpus_format" not in body["metadata"]
