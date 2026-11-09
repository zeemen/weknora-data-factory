"""本地加工平面（本地 OCR / 本地视觉模型 / 只本地模式）的测试。

产品形态是「加工在本机、成果才上云」：数据团队各自部署 OCR 与视觉模型，
只有加工好的正文上行。这里锁住四件事：

1. 地址判定：哪些算本机/内网（连通 Docker 服务名与 Tailscale 网段）；
2. 本地端点必须绕开代理，否则「模型起着却连不上」；
3. LOCAL_ONLY 是硬闸：云端 OCR / 视觉 / 大模型一律不发请求；
4. 本地优先只把「识别不足」的页升级到云端，不是整份重跑。

全部不联网：HTTP 层用 FakeClient / monkeypatch 顶替。
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.factory import create_app
from app.services import egress, extraction, ocr, unlimited_ocr, vision


def base_settings(tmp_path: Path, **overrides) -> Settings:
    return Settings(
        app_env="test",
        database_url=f"sqlite:///{tmp_path / 'compute.db'}",
        data_dir=tmp_path / "data",
        weknora_mock_mode=True,
        weknora_default_kb_id="demo-kb",
        bootstrap_email="admin@zhishi.local",
        bootstrap_password="zhishi-2026",
        job_inline=True,
        **overrides,
    )


def capabilities_of(settings: Settings) -> dict:
    client = TestClient(create_app(settings))
    with client:
        return client.get("/api/v1/meta/capabilities").json()


def test_endpoint_classification() -> None:
    """本地判定要覆盖真实部署里出现过的写法。"""
    local = [
        "http://localhost:11434/v1",
        "http://127.0.0.1:8001/v1",
        "http://[::1]:8080/v1",
        "http://10.0.3.7:8000/v1",
        "http://192.168.1.9:8000/v1",
        "http://172.20.0.3:8000/v1",
        "http://100.64.1.2:8000/v1",  # Tailscale / 运营商 NAT 段
        "http://gpu-node.local/v1",
        "http://ollama:11434/v1",  # Docker Compose 服务名
        "http://vllm/v1",
    ]
    cloud = [
        "https://api.deepseek.com/v1",
        "https://aip.baidubce.com",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "https://8.8.8.8/v1",
        "http://vision.test/v1",
    ]
    for url in local:
        assert egress.is_local_endpoint(url), url
        assert egress.location_of(url) == "local", url
    for url in cloud:
        assert not egress.is_local_endpoint(url), url
        assert egress.location_of(url) == "cloud", url
    assert egress.location_of("") == "unset"
    assert egress.blocked("https://api.deepseek.com", local_only=True) is True
    assert egress.blocked("http://127.0.0.1:11434", local_only=True) is False


def test_local_only_disables_cloud_ocr(tmp_path: Path) -> None:
    """只本地模式下，云端 OCR 连「可用」都不该报 —— 否则界面会误导用户。

    LOCAL_ONLY 不再把引擎模式强制压成 local（改由 resolve_ocr_mode 原样返回
    OCR_ENGINE），而是把拦截下沉到 unlimited_ocr.available()：云端后端在 LOCAL_ONLY
    下返回 False，自托管本地后端则放行（不出内网）。真正保证出网被挡的是
    _unlimited_usable() 这道闸，而不是模式字符串本身。
    """
    settings = base_settings(
        tmp_path,
        local_only=True,
        baidu_ocr_api_key="key",
        baidu_ocr_secret_key="secret",
        ocr_engine="auto",
    )
    assert unlimited_ocr.available(settings) is False
    info = unlimited_ocr.describe(settings)
    assert info["available"] is False
    assert info["label"] == "云端识别已关闭"
    assert "LOCAL_ONLY" in info["hint"]
    # 接口层拦截：云端不可用时，无论引擎模式字符串是什么，都不会真正发起云端请求。
    assert extraction._unlimited_usable(settings) is False


def test_local_only_allows_self_hosted_backend(tmp_path: Path) -> None:
    """只本地模式下，指向内网的本地 Unlimited-OCR 后端应当放行 —— 这才是「加工在本地」。

    反例：若把 LOCAL_UNLIMITED_OCR_BASE_URL 误配成公网域名，则同样被拒，
    不能成为悄悄出网的口子。
    """
    inner = base_settings(
        tmp_path,
        local_only=True,
        unlimited_ocr_backend="local",
        local_unlimited_ocr_base_url="http://192.168.1.10:7860",
    )
    assert unlimited_ocr.available(inner) is True
    assert unlimited_ocr.describe(inner)["location"] == "local"
    assert extraction._unlimited_usable(inner) is True

    public = base_settings(
        tmp_path,
        local_only=True,
        unlimited_ocr_backend="local",
        local_unlimited_ocr_base_url="https://ocr.example.com",
    )
    assert unlimited_ocr.available(public) is False
    assert extraction._unlimited_usable(public) is False


def test_local_only_skips_cloud_vision(tmp_path: Path) -> None:
    settings = base_settings(
        tmp_path,
        local_only=True,
        vision_enabled=True,
        vision_base_url="https://api.example.com/v1",
        vision_model="qwen-vl-max",
    )
    assert vision.build_client(settings) is None
    assert vision.describe_available(settings) is False
    info = capabilities_of(settings)["vision"]
    assert info["available"] is False
    assert info["label"] == "画面理解已跳过"
    assert "LOCAL_ONLY" in info["hint"]


class _FakeHttpClient:
    """替身 httpx.Client：只关心构造参数和一次 POST。"""

    def __init__(self, captured: dict) -> None:
        self.captured = captured

    def __call__(self, **kwargs) -> _FakeHttpClient:  # 让实例本身可当工厂用
        self.captured.update(kwargs)
        return self

    def __enter__(self) -> _FakeHttpClient:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def post(self, url: str, json: dict | None = None, headers: dict | None = None):
        return httpx.Response(
            200,
            json={
                "model": "local-vl",
                "choices": [
                    {
                        "message": {
                            "content": json_module.dumps(
                                {
                                    "kind": "diagram",
                                    "description": "直角三角形 ABC，直角边 a、b，斜边 c。",
                                    "confidence": 80,
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ],
            },
        )


json_module = json


def _vision_image(tmp_path: Path) -> Path:
    image = tmp_path / "figure.png"
    image.write_bytes(
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    )
    return image


def test_local_vision_bypasses_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """本机视觉模型必须直连：部署机上的 HTTP_PROXY 够不到 127.0.0.1。"""
    captured: dict = {}
    monkeypatch.setattr(vision.httpx, "Client", _FakeHttpClient(captured))

    settings = base_settings(
        tmp_path,
        vision_enabled=True,
        vision_base_url="http://127.0.0.1:8001/v1",
        vision_model="qwen2.5-vl",
    )
    client = vision.build_client(settings)
    assert client is not None
    assert client.location == "local"

    report = client.describe(_vision_image(tmp_path))
    assert report.location == "local"
    assert captured["trust_env"] is False


def test_cloud_vision_keeps_env_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """公网地址照旧走代理：企业出口常常只能靠代理出去。"""
    captured: dict = {}
    monkeypatch.setattr(vision.httpx, "Client", _FakeHttpClient(captured))

    settings = base_settings(
        tmp_path,
        vision_enabled=True,
        vision_base_url="https://api.example.com/v1",
        vision_model="qwen-vl-max",
    )
    client = vision.build_client(settings)
    assert client is not None
    client.describe(_vision_image(tmp_path))
    assert captured["trust_env"] is True


def _blank_pdf(path: Path, pages: int = 2) -> Path:
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    writer.write(path)
    return path


def _result(text: str, confidence: float) -> ocr.OcrResult:
    return ocr.OcrResult(
        lines=[ocr.OcrLine(text=text, confidence=confidence, top=0.0, height=10.0)]
    )


def test_local_first_escalates_only_weak_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """本地优先 = 只把识别不行的页送去云端，识别好的页绝不重复付费。"""
    settings = base_settings(tmp_path, ocr_engine="local_first")
    target = _blank_pdf(tmp_path / "scanned.pdf", pages=2)

    strong = _result("这一页正文识别完整，标点齐全，段落结构清晰。" * 5, 0.93)
    weak = _result("a2+b2=c2", 0.55)

    monkeypatch.setattr(
        extraction, "_ocr_pdf_pages", lambda path, pages, settings_: {1: weak, 2: strong}
    )
    escalated: list[int] = []

    def fake_cloud(path, pages, settings_):
        escalated.extend(pages)
        return {}, None

    monkeypatch.setattr(extraction, "_cloud_pdf_pages", fake_cloud)

    sections = extraction._pdf_sections(target, settings)

    assert escalated == [1], "只有第 1 页该升级到云端"
    assert len(sections) == 2
    assert "a2+b2=c2" in sections[0].text


def test_local_first_skips_cloud_when_all_pages_are_good(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = base_settings(tmp_path, ocr_engine="local_first")
    target = _blank_pdf(tmp_path / "clean.pdf", pages=1)
    strong = _result("识别质量良好的一页正文。" * 10, 0.95)

    monkeypatch.setattr(
        extraction, "_ocr_pdf_pages", lambda path, pages, settings_: {1: strong}
    )

    def boom(*args, **kwargs):
        raise AssertionError("识别质量达标时不应调用云端")

    monkeypatch.setattr(extraction, "_cloud_pdf_pages", boom)

    sections = extraction._pdf_sections(target, settings)
    assert len(sections) == 1


def test_local_first_image_escalates_when_text_is_thin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """图里只捞出几个字（典型是公式图 / 受力图）时才值得花钱送云端。"""
    settings = base_settings(tmp_path, ocr_engine="local_first")
    image = _vision_image(tmp_path)
    calls: list[str] = []

    monkeypatch.setattr(extraction.ocr, "available", lambda: True)
    monkeypatch.setattr(extraction.ocr, "read_image", lambda path: object())
    monkeypatch.setattr(
        extraction.ocr,
        "recognize",
        lambda img, **kwargs: _result("A B C", 0.62),
    )
    cloud_section = extraction.ExtractedSection(
        title="勾股定理",
        text="直角三角形两直角边的平方和等于斜边的平方。",
        locator="图片识别（云端识别）",
        confidence=72,
        ocr=True,
        ocr_engine=unlimited_ocr.ENGINE,
    )
    monkeypatch.setattr(
        extraction,
        "_cloud_file_section",
        lambda path, settings_, kind_label: (calls.append(kind_label), (cloud_section, None))[1],
    )

    sections = extraction._image_sections(image, settings)

    assert calls == ["图片识别"]
    assert sections[0].ocr_engine == unlimited_ocr.ENGINE


def test_capabilities_reports_compute_plane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """前端要靠这段说明「这次处理谁会出网」，不能只说一句 available。"""
    monkeypatch.setattr(ocr, "available", lambda: False)

    local_only_line = capabilities_of(
        base_settings(
            tmp_path,
            llm_enabled=True,
            llm_base_url="http://127.0.0.1:11434/v1",
            llm_model="qwen2.5:7b",
            vision_enabled=True,
            vision_base_url="http://127.0.0.1:8001/v1",
            vision_model="qwen2.5-vl",
        )
    )
    compute = local_only_line["compute"]
    assert compute["label"] == "本地加工"
    assert compute["local_only"] is False
    locations = {item["key"]: item["location"] for item in compute["items"]}
    assert locations == {"ocr": "off", "vision": "local", "extractor": "local"}
    assert "正文" in compute["outbound"]

    hybrid = capabilities_of(
        base_settings(
            tmp_path,
            llm_enabled=True,
            llm_base_url="https://api.deepseek.com/v1",
            llm_model="deepseek-chat",
            vision_enabled=True,
            vision_base_url="https://api.example.com/v1",
            vision_model="qwen-vl-max",
        )
    )
    assert hybrid["compute"]["label"] == "混合加工"
    assert {item["location"] for item in hybrid["compute"]["items"]} == {"cloud", "off"}
    assert hybrid["extractor"]["location"] == "cloud"
    assert hybrid["vision"]["location"] == "cloud"

    locked = capabilities_of(
        base_settings(
            tmp_path,
            local_only=True,
            llm_enabled=True,
            llm_base_url="https://api.deepseek.com/v1",
            llm_model="deepseek-chat",
        )
    )
    assert locked["compute"]["label"] == "仅本地加工"
    assert locked["extractor"]["engine"] == "rules"
    assert "LOCAL_ONLY" in locked["extractor"]["hint"]
