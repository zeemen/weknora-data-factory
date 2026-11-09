"""pdf-inspector 接入管线的测试。

pdf-inspector 负责「有文字层」PDF 的结构化抽取（标题层级、表格、阅读顺序、
`needs_ocr` 标记），与扫描件 OCR 是两回事。这里验证：原生文字页变成带 Markdown
的单元、被 `needs_ocr` 标记的页才会转交 OCR，以及默认 pypdf 路径不受影响。

真实 wheel 已是基础依赖，所以可以用 PDF-OCR 仓库里的真实样例 PDF 做端到端验证；
mock 用例则把原生库挡在外面，保证纯逻辑稳定。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings
from app.services import extraction, ocr
from app.services.extraction import extract_sections

FIXTURE_DIR = Path("PDF-OCR/pdf-inspector/tests/fixtures")


def make_result(*texts: str, confidence: float = 0.95):
    return ocr.OcrResult(
        lines=[ocr.OcrLine(text=text, confidence=confidence) for text in texts]
    )


class _FakePage:
    def __init__(self, page: int, markdown: str, needs_ocr: bool):
        self.page = page
        self.markdown = markdown
        self.needs_ocr = needs_ocr
        self.ocr_reason = None


class _FakeResult:
    def __init__(self, pages):
        self.pages = pages
        self.pages_needing_ocr = [p.page + 1 for p in pages if p.needs_ocr]
        self.pages_with_tables: list[int] = []
        self.pages_with_columns: list[int] = []
        self.is_complex = False


class _FakeInspector:
    def __init__(self, pages):
        self._pages = pages

    def extract_pages_markdown(self, _path):
        return _FakeResult(self._pages)


# ----------------------------------------------------- 原生文字页 + OCR 路由


def test_inspector_native_markdown_preserved_and_scanned_routed(tmp_path, monkeypatch):
    """第 1 页有文字层 -> 原生 Markdown 单元；第 2 页 needs_ocr -> 交 OCR。"""
    pages = [
        _FakePage(0, "# 第一章 勾股定理\n\n直角三角形两直角边的平方和等于斜边的平方。", False),
        _FakePage(1, "", True),
    ]
    monkeypatch.setattr(extraction, "_inspector_module", lambda: _FakeInspector(pages))
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(
        ocr,
        "recognize_pdf_pages",
        lambda *a, **k: [(2, make_result("扫描页上的文字内容。", confidence=0.9))],
    )

    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake-but-unused-by-mock")

    sections = extract_sections(pdf, Settings(pdf_extractor="pdf_inspector"))

    native = [s for s in sections if not s.ocr]
    recognized = [s for s in sections if s.ocr]
    assert native, "原生文字页应生成一个单元"
    assert native[0].title == "第一章 勾股定理"
    assert "平方和等于斜边的平方" in native[0].text
    assert native[0].confidence == 78  # 原生文字层，不是识别
    assert any("图片识别" in s.locator for s in recognized)
    assert recognized[0].text.strip() == "扫描页上的文字内容。"


def test_inspector_empty_markdown_page_is_routed_to_ocr(tmp_path, monkeypatch):
    """needs_ocr 为 False 但 Markdown 为空（CID 乱码被清洗成空）也应送 OCR。"""
    pages = [_FakePage(0, "  \n  ", False)]
    monkeypatch.setattr(extraction, "_inspector_module", lambda: _FakeInspector(pages))
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(
        ocr,
        "recognize_pdf_pages",
        lambda *a, **k: [(1, make_result("实际读到的文字。", confidence=0.88))],
    )

    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    sections = extract_sections(pdf, Settings(pdf_extractor="pdf_inspector"))
    assert sections and sections[0].ocr is True


def test_inspector_unavailable_falls_back_to_pypdf(tmp_path, monkeypatch):
    """pdf_inspector 没装时静默退回 pypdf，绝不抛错。"""
    called: dict[str, bool] = {"inspector": False}

    def fake_module():
        called["inspector"] = True
        return None

    monkeypatch.setattr(extraction, "_inspector_module", fake_module)
    monkeypatch.setattr(ocr, "available", lambda: False)

    from pypdf import PdfWriter

    pdf = tmp_path / "blank.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    with pdf.open("wb") as handle:
        writer.write(handle)

    with pytest.raises(extraction.EmptyDocumentError):
        extract_sections(pdf, Settings(pdf_extractor="pdf_inspector"))

    assert called["inspector"] is True  # 确实尝试过，只是拿不到模块


# ----------------------------------------------------- 默认路径不受影响


def test_default_pypdf_path_skips_inspector(tmp_path, monkeypatch):
    """PDF_EXTRACTOR 默认 pypdf：不应调用 pdf-inspector。"""
    called: dict[str, bool] = {"inspector": False}

    def fake_module():
        called["inspector"] = True
        raise AssertionError("pypdf 模式下不应该加载 pdf-inspector")

    monkeypatch.setattr(extraction, "_inspector_module", fake_module)
    monkeypatch.setattr(ocr, "available", lambda: False)

    from pypdf import PdfWriter

    pdf = tmp_path / "blank.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    with pdf.open("wb") as handle:
        writer.write(handle)

    with pytest.raises(extraction.EmptyDocumentError):
        extract_sections(pdf)  # 默认 settings

    assert called["inspector"] is False


# ----------------------------------------------------- 真实 wheel 端到端


@pytest.mark.skipif(
    not (FIXTURE_DIR / "shannon-entropy-p1-2.pdf").exists(),
    reason="PDF-OCR 样例 PDF 不在本地",
)
def test_inspector_real_text_pdf_produces_markdown():
    """真实文字型 PDF：pdf-inspector 应抽出处带标题层级的 Markdown。"""
    fixture = FIXTURE_DIR / "shannon-entropy-p1-2.pdf"
    sections = extract_sections(fixture, Settings(pdf_extractor="pdf_inspector"))

    assert len(sections) >= 1
    # 至少一页应给出有实质内容的正文（英文论文正文）
    assert any(len(s.text.strip()) > 200 for s in sections)
    # 标题抽取应命中某一页的标题行
    assert any(s.title for s in sections)
