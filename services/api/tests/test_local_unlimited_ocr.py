"""自托管 Unlimited-OCR 2 本地后端适配层的单元测试。

真实模型需要一台 NVIDIA GPU 服务器，本机（macOS）跑不了，所以这里用
httpx.MockTransport 按 webui 的接口契约模拟一套服务，锁住接线逻辑。
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.services import local_unlimited_ocr
from app.services.unlimited_ocr import UnlimitedOcrError

JOB_ID = "a" * 32
PAGE1_MD = "# 第一章 勾股定理\n\n直角三角形两直角边的平方和等于斜边的平方。\n\n| 边长 | 值 |\n|---|---|\n| a | 3 |\n| b | 4 |"
PAGE2_MD = "第二章内容，纯正文段落。"


def _make_transport():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/api/jobs":
            return httpx.Response(200, json={"id": JOB_ID})
        if request.method == "GET" and path == f"/api/jobs/{JOB_ID}":
            return httpx.Response(
                200,
                json={"status": "completed", "pages": [{"number": 1}, {"number": 2}]},
            )
        if path == f"/api/jobs/{JOB_ID}/page-result/1":
            return httpx.Response(200, json={"page": 1, "markdown": PAGE1_MD})
        if path == f"/api/jobs/{JOB_ID}/page-result/2":
            return httpx.Response(200, json={"page": 2, "markdown": PAGE2_MD})
        return httpx.Response(404, json={"detail": "not found"})

    return httpx.MockTransport(handler)


@pytest.fixture
def local_settings(tmp_path: Path):
    local_unlimited_ocr.reset()
    settings = Settings(
        unlimited_ocr_backend="local",
        local_unlimited_ocr_base_url="http://gpu.local:7860",
    )
    yield settings
    local_unlimited_ocr.reset()


def test_available_and_describe_reflect_local_backend(local_settings):
    assert local_unlimited_ocr.available(local_settings) is True
    info = local_unlimited_ocr.describe(local_settings)
    assert info["available"] is True
    assert info["location"] == "local"
    assert "本地" in info["label"]


def test_unconfigured_local_backend_is_unavailable():
    settings = Settings(unlimited_ocr_backend="local", local_unlimited_ocr_base_url="")
    assert local_unlimited_ocr.available(settings) is False
    info = local_unlimited_ocr.describe(settings)
    assert info["available"] is False
    assert info["location"] == "off"


def test_page_range_mapping_is_one_indexed_comma_list():
    assert local_unlimited_ocr._page_range_from_filter(None) == ""
    assert local_unlimited_ocr._page_range_from_filter([0, 4, 7]) == "1,5,8"


def test_parse_file_assembles_pages_and_blocks(local_settings, tmp_path: Path):
    local_unlimited_ocr.configure(transport=_make_transport())
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")

    document = local_unlimited_ocr.parse_file(pdf, local_settings)

    assert document.engine == "unlimited-ocr"
    assert len(document.pages) == 2
    # 第 1 页：标题块 + 表格正文块
    page1 = document.page(1)
    assert page1 is not None
    titles = [b for b in page1.blocks if b.kind == "title"]
    texts = [b for b in page1.blocks if b.kind == "text"]
    assert titles and titles[0].text == "第一章 勾股定理"
    assert texts and "| 边长 |" in texts[0].text
    # 第 2 页：纯正文，应被聚成 text 块（无非标题）
    page2 = document.page(2)
    assert page2 is not None
    assert all(b.kind == "text" for b in page2.blocks)
    assert "第二章" in page2.blocks[0].text


def test_parse_file_failed_job_raises(local_settings, tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/jobs":
            return httpx.Response(200, json={"id": JOB_ID})
        if request.url.path == f"/api/jobs/{JOB_ID}":
            return httpx.Response(200, json={"status": "failed", "error": "模型显存不足"})
        return httpx.Response(404, json={"detail": "x"})

    local_unlimited_ocr.configure(transport=httpx.MockTransport(handler))
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    with pytest.raises(UnlimitedOcrError) as excinfo:
        local_unlimited_ocr.parse_file(pdf, local_settings)
    assert "模型显存不足" in str(excinfo.value)


def test_parse_file_caches_by_content(tmp_path: Path, local_settings):
    calls: dict[str, int] = {"submit": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/jobs":
            calls["submit"] += 1
            return httpx.Response(200, json={"id": JOB_ID})
        if request.url.path == f"/api/jobs/{JOB_ID}":
            return httpx.Response(
                200, json={"status": "completed", "pages": [{"number": 1}]}
            )
        if request.url.path == f"/api/jobs/{JOB_ID}/page-result/1":
            return httpx.Response(200, json={"page": 1, "markdown": PAGE2_MD})
        return httpx.Response(404, json={"detail": "x"})

    local_unlimited_ocr.configure(transport=httpx.MockTransport(handler))
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    cache_dir = tmp_path / "ocr-cache"

    local_unlimited_ocr.parse_file(pdf, local_settings, cache_dir=cache_dir)
    local_unlimited_ocr.parse_file(pdf, local_settings, cache_dir=cache_dir)

    # 第二次应命中缓存，不再提交任务
    assert calls["submit"] == 1
