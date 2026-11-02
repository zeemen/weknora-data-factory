"""视觉模型（学科示意图理解）的测试。

全部走 `httpx.MockTransport` 与 monkeypatch，不联网、不需要真实视觉模型。
覆盖：客户端配置与回落、成功解析、坏输出、HTTP 失败、能力接口三种状态、
端到端（OCR 无文字的示意图 → 视觉描述单元 → vision_description 待确认项）。
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.factory import create_app
from app.services import vision

# 1x1 像素 PNG，只为让客户端有字节可读；视觉模型本身被 mock。
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def vision_settings(tmp_path: Path, **overrides) -> Settings:
    return Settings(
        app_env="test",
        database_url=f"sqlite:///{tmp_path / 'vision.db'}",
        data_dir=tmp_path / "data",
        weknora_mock_mode=True,
        weknora_default_kb_id="demo-kb",
        bootstrap_email="admin@zhishi.local",
        bootstrap_password="zhishi-2026",
        job_inline=True,
        **{
            "vision_enabled": True,
            "vision_base_url": "http://vision.test/v1",
            "vision_model": "qwen-vl-test",
            **overrides,
        },
    )


def chat_reply(payload: dict) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "qwen-vl-test",
            "usage": {"prompt_tokens": 10, "completion_tokens": 20},
            "choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}],
        },
    )


def test_build_client_requires_explicit_config(tmp_path: Path) -> None:
    settings = vision_settings(tmp_path, vision_enabled=False)
    assert vision.build_client(settings) is None
    assert vision.describe_available(settings) is False


def test_build_client_falls_back_to_llm_config(tmp_path: Path) -> None:
    settings = vision_settings(
        tmp_path,
        vision_base_url="",
        vision_model="",
        llm_enabled=True,
        llm_base_url="http://llm.test/v1",
        llm_model="vlm-main",
        llm_api_key="llm-key",
    )
    client = vision.build_client(settings)
    assert client is not None
    assert client.model == "vlm-main"
    assert client.base_url == "http://llm.test/v1"
    assert client.api_key == "llm-key"


def test_describe_sends_image_and_parses_reply(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return chat_reply(
            {
                "kind": "diagram",
                "description": "直角三角形 ABC，直角边 a、b 与斜边 c，标注 a²+b²=c²。",
                "confidence": 82,
            }
        )

    settings = vision_settings(tmp_path)
    client = vision.VisionClient(settings, transport=httpx.MockTransport(handler))
    image = tmp_path / "figure.png"
    image.write_bytes(TINY_PNG)

    report = client.describe(image, hint="八年级数学")

    assert report.kind == "diagram"
    assert "a²+b²=c²" in report.description
    assert report.confidence == 82
    assert report.model == "qwen-vl-test"

    body = json.loads(seen[0].content)
    assert body["model"] == "qwen-vl-test"
    content = body["messages"][1]["content"]
    assert content[0]["type"] == "text"
    assert "八年级数学" in content[0]["text"]
    image_part = content[1]["image_url"]["url"]
    assert image_part.startswith("data:image/png;base64,")
    assert base64.b64decode(image_part.split(",", 1)[1]) == TINY_PNG


def test_describe_rejects_unsupported_format(tmp_path: Path) -> None:
    settings = vision_settings(tmp_path)
    client = vision.VisionClient(settings)
    image = tmp_path / "figure.tiff"
    image.write_bytes(b"ii")
    with pytest.raises(vision.VisionError, match="不支持"):
        client.describe(image)


def test_describe_wraps_bad_json(tmp_path: Path) -> None:
    settings = vision_settings(tmp_path)
    client = vision.VisionClient(
        settings,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={"choices": [{"message": {"content": "这张图看起来是一个三角形"}}]},
            )
        ),
    )
    image = tmp_path / "figure.png"
    image.write_bytes(TINY_PNG)
    with pytest.raises(vision.VisionError, match="JSON"):
        client.describe(image)


def test_describe_surfaces_http_errors(tmp_path: Path) -> None:
    settings = vision_settings(tmp_path)
    client = vision.VisionClient(
        settings,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(401, text="unauthorized")
        ),
    )
    image = tmp_path / "figure.png"
    image.write_bytes(TINY_PNG)
    with pytest.raises(vision.VisionError, match="401"):
        client.describe(image)


def test_capabilities_reports_vision_states(tmp_path: Path) -> None:
    def capabilities(**overrides) -> dict:
        client = TestClient(create_app(vision_settings(tmp_path, **overrides)))
        with client:
            return client.get("/api/v1/meta/capabilities").json()

    off = capabilities(vision_enabled=False)
    assert off["vision"]["available"] is False
    assert off["vision"]["label"] == "画面理解未开启"

    misconfigured = capabilities(
        vision_enabled=True, vision_base_url="", vision_model=""
    )
    assert misconfigured["vision"]["available"] is False
    assert misconfigured["vision"]["label"] == "画面理解未配置"

    ready = capabilities()
    assert ready["vision"]["available"] is True
    assert "qwen-vl-test" in ready["vision"]["label"]


def _patch_local_ocr(monkeypatch: pytest.MonkeyPatch, lines: int) -> None:
    """让本地 OCR 可用且返回指定行数，绕开真实 Paddle 模型。"""

    class FakeResult:
        def __init__(self, count: int) -> None:
            self.lines = [object()] * count
            self.dropped = 0
            self.mean_confidence = 0.9

        def paragraphs(self) -> list[str]:
            return ["直角三角形 ABC 中，a² + b² = c²。"] if self.lines else []

    monkeypatch.setattr("app.services.extraction.ocr.available", lambda: True)
    monkeypatch.setattr(
        "app.services.extraction.ocr.read_image", lambda path: object()
    )
    monkeypatch.setattr(
        "app.services.extraction.ocr.recognize",
        lambda image, **kwargs: FakeResult(lines),
    )


def test_image_with_text_gains_vision_annotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_local_ocr(monkeypatch, lines=3)

    def fake_build(settings, transport=None):
        class FakeClient:
            def describe(self, image_path: Path, *, hint: str = ""):
                return vision.VisionReport(
                    kind="mixed",
                    description="一幅教材插图：直角三角形旁标注了勾股定理公式。",
                    confidence=80,
                    model="qwen-vl-test",
                )

        return FakeClient()

    monkeypatch.setattr("app.services.extraction.vision.build_client", fake_build)

    client = TestClient(create_app(vision_settings(tmp_path)))
    with client:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "admin@zhishi.local", "password": "zhishi-2026"},
        )
        assert login.status_code == 200
        batch = client.post(
            "/api/v1/batches",
            json={
                "name": "图片附注",
                "scope_type": "industry",
                "purpose": "education_tutoring",
                "industry_code": "education",
                "chain_code": "basic-content",
                "enterprise_id": "demo-education",
                "attributes": {
                    "province": "江苏",
                    "grade": "初二",
                    "subject": "数学",
                    "publisher": "江苏凤凰教育出版社",
                    "edition": "2025 版",
                    "semester": "上册",
                },
            },
        ).json()
        upload = client.post(
            f"/api/v1/batches/{batch['id']}/assets",
            files=[("files", ("figure.png", TINY_PNG, "image/png"))],
        )
        assert upload.status_code == 200, upload.text
        processed = client.post(f"/api/v1/batches/{batch['id']}/process")
        assert processed.status_code == 202, processed.text

        units = client.get(f"/api/v1/batches/{batch['id']}").json()["units"]
        assert len(units) == 1
        vision_meta = units[0]["metadata_json"]["vision"]
        assert vision_meta["kind"] == "mixed"
        assert "勾股定理" in vision_meta["description"]
        assert vision_meta["model"] == "qwen-vl-test"
        # 有 OCR 正文的图片，描述只是附注：不额外开待确认项。
        issues = client.get(f"/api/v1/batches/{batch['id']}").json()["issues"]
        assert not [i for i in issues if i["code"] == "vision_description"]


def test_textless_diagram_becomes_confirmed_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OCR 捞不出字的几何图：视觉描述成为待确认单元，且必须带提醒。"""
    _patch_local_ocr(monkeypatch, lines=0)

    def fake_build(settings, transport=None):
        class FakeClient:
            def describe(self, image_path: Path, *, hint: str = ""):
                return vision.VisionReport(
                    kind="diagram",
                    description="平面几何图：三角形 ABC，D 为 BC 边中点，连接 AD 并延长至 E。",
                    confidence=75,
                    model="qwen-vl-test",
                )

        return FakeClient()

    monkeypatch.setattr("app.services.extraction.vision.build_client", fake_build)

    client = TestClient(create_app(vision_settings(tmp_path)))
    with client:
        client.post(
            "/api/v1/auth/login",
            json={"email": "admin@zhishi.local", "password": "zhishi-2026"},
        )
        batch = client.post(
            "/api/v1/batches",
            json={
                "name": "纯图形",
                "scope_type": "industry",
                "purpose": "education_tutoring",
                "industry_code": "education",
                "chain_code": "basic-content",
                "enterprise_id": "demo-education",
                "attributes": {
                    "province": "江苏",
                    "grade": "初二",
                    "subject": "数学",
                    "publisher": "江苏凤凰教育出版社",
                    "edition": "2025 版",
                    "semester": "上册",
                },
            },
        ).json()
        upload = client.post(
            f"/api/v1/batches/{batch['id']}/assets",
            files=[("files", ("geometry.png", TINY_PNG, "image/png"))],
        )
        assert upload.status_code == 200, upload.text
        processed = client.post(f"/api/v1/batches/{batch['id']}/process")
        assert processed.status_code == 202, processed.text

        units = client.get(f"/api/v1/batches/{batch['id']}").json()["units"]
        assert len(units) == 1
        assert "D 为 BC 边中点" in units[0]["content"]
        assert units[0]["source_locator"].startswith("画面理解")
        assert units[0]["confidence"] <= 60

        issues = client.get(f"/api/v1/batches/{batch['id']}").json()["issues"]
        vision_issues = [i for i in issues if i["code"] == "vision_description"]
        assert len(vision_issues) == 1
        assert "视觉模型" in vision_issues[0]["detail"]
