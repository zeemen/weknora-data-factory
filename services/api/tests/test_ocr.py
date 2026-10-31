"""OCR 适配层的单元测试与管线接入测试。

这里刻意不加载真实 PaddleOCR：一次模型加载要几百毫秒到几秒，还会联网
下载权重，放进单元测试只会让它变成「偶尔超时」。真实识别由
`scripts/check_ocr.py` 单独跑，这里验证的是**接线是否正确**。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services import ocr
from app.services.extraction import EmptyDocumentError, UnsupportedFileError, extract_sections


def make_result(*texts: str, confidence: float = 0.95) -> ocr.OcrResult:
    return ocr.OcrResult(
        lines=[ocr.OcrLine(text=text, confidence=confidence) for text in texts]
    )


# ---------------------------------------------------------------- 结果解析


def test_normalize_reads_paddleocr_3_payload():
    """3.x 用 rec_texts / rec_scores / rec_boxes 三组平行数组。"""
    raw = [
        {
            "rec_texts": ["勾股定理", "直角三角形两直角边"],
            "rec_scores": [0.98, 0.91],
            "rec_boxes": [[10, 20, 200, 44], [10, 60, 300, 84]],
        }
    ]
    lines = ocr._normalize(raw)

    assert [line.text for line in lines] == ["勾股定理", "直角三角形两直角边"]
    assert lines[0].confidence == pytest.approx(0.98)
    # 上边缘与高度要取出来，段落重建靠它们判断行间距
    assert lines[0].top == 20
    assert lines[0].height == 24


def test_normalize_reads_paddleocr_2_payload():
    """2.x 返回 [[box, (text, score)], ...]，四点坐标。"""
    raw = [
        [
            [[[10, 20], [200, 20], [200, 44], [10, 44]], ("密度", 0.93)],
            [[[10, 60], [300, 60], [300, 84], [10, 84]], ("单位体积的质量", 0.88)],
        ]
    ]
    lines = ocr._normalize(raw)

    assert [line.text for line in lines] == ["密度", "单位体积的质量"]
    assert lines[0].confidence == pytest.approx(0.93)
    assert lines[0].top == 20
    assert lines[0].height == 24


def test_normalize_handles_numpy_scalars_from_paddleocr():
    """PaddleOCR 真实返回的是 numpy 标量，不是 Python float。

    早期实现用 `isinstance(value, float)` 判断矩形，numpy 标量全部不满足，
    行位置被丢成 None，段落只能靠句末标点切 —— 结果「第三节 勾股定理」
    这种标题会被粘进正文。这条用例锁住这个回归。
    """
    np = pytest.importorskip("numpy")
    raw = [
        {
            "rec_texts": ["第三节 勾股定理", "直角三角形两条直角边的平方和"],
            "rec_scores": [np.float32(0.97), np.float32(0.93)],
            "rec_boxes": np.array([[10, 20, 300, 64], [10, 130, 400, 174]], dtype=np.float32),
        }
    ]
    lines = ocr._normalize(raw)

    assert lines[0].top == 20
    assert lines[0].height == 44
    # 标题与正文之间拉了 110px，明显超过行高，应该分成两段
    assert ocr.OcrResult(lines=lines).paragraphs() == [
        "第三节 勾股定理",
        "直角三角形两条直角边的平方和",
    ]


def test_normalize_tolerates_garbage():
    """模型升级或返回空值时不能抛异常，否则整份资料会被判死。"""
    assert ocr._normalize(None) == []
    assert ocr._normalize([None]) == []
    assert ocr._normalize([[["bad"]]]) == []


# ---------------------------------------------------------------- 段落重建


def test_paragraphs_merges_wrapped_chinese_lines():
    """OCR 按视觉行返回，一句中文常被切成两行。直接拼换行会让切分器
    把短行当篇名，也会让交付正文满是断行。"""
    result = ocr.OcrResult(
        lines=[
            ocr.OcrLine("直角三角形两条直角边的平方和", 0.95),
            ocr.OcrLine("等于斜边的平方。", 0.95),
            ocr.OcrLine("这就是勾股定理。", 0.95),
        ]
    )
    assert result.paragraphs() == [
        "直角三角形两条直角边的平方和等于斜边的平方。",
        "这就是勾股定理。",
    ]


def test_paragraphs_keeps_space_between_english_words():
    result = ocr.OcrResult(
        lines=[
            ocr.OcrLine("Pythagorean theorem states", 0.9),
            ocr.OcrLine("that a² + b² = c².", 0.9),
        ]
    )
    assert result.paragraphs() == ["Pythagorean theorem states that a² + b² = c²."]


def test_paragraphs_breaks_on_vertical_gap():
    """行尾没有标点时，靠行间距判断换段：标题与正文之间通常拉得开。"""
    result = ocr.OcrResult(
        lines=[
            ocr.OcrLine("第一节 勾股定理", 0.9, top=10, height=20),
            ocr.OcrLine("直角三角形", 0.9, top=80, height=20),
        ]
    )
    assert result.paragraphs() == ["第一节 勾股定理", "直角三角形"]


# ---------------------------------------------------------------- 置信度


def test_section_heading_breaks_even_with_tight_line_spacing():
    """标题和正文行距一样时，靠间距分不开 —— 必须靠中文序号这个排版信号。

    真机验证时踩过：8 行内容因为标题被粘进正文，整段超过标题长度阈值，
    切分完全失效，一页只出一个知识单元。
    """
    result = ocr.OcrResult(
        lines=[
            ocr.OcrLine("一、赵爽弦图", 0.98, top=10, height=40),
            ocr.OcrLine("用四个全等的直角三角形拼成一个大正方形", 0.98, top=55, height=40),
        ]
    )
    assert result.paragraphs() == [
        "一、赵爽弦图",
        "用四个全等的直角三角形拼成一个大正方形",
    ]


def test_sentence_starting_with_number_is_not_a_heading():
    """正文里的「三、四年间，他一直在这里工作。」是句子，不是小节标题。"""
    result = ocr.OcrResult(
        lines=[ocr.OcrLine("三、四年间，他一直在这里工作。", 0.9, top=0, height=40)]
    )
    assert result.paragraphs() == ["三、四年间，他一直在这里工作。"]


def test_low_confidence_lines_are_dropped(monkeypatch, tmp_path: Path):
    """错字比没有更危险：低于阈值的行必须丢弃并计数。"""
    monkeypatch.setattr(ocr, "_build_engine", lambda *a, **k: _FakeEngine())

    result = ocr.recognize(
        "fake-image",
        lang="ch",
        cache_dir=tmp_path,
        min_confidence=0.5,
    )

    assert [line.text for line in result.lines] == ["可信的一行"]
    assert result.dropped == 1


class _FakeEngine:
    def predict(self, _image):
        return [
            {
                "rec_texts": ["可信的一行", "乱码行"],
                "rec_scores": [0.97, 0.21],
                "rec_boxes": [[0, 0, 100, 20], [0, 30, 100, 50]],
            }
        ]


def test_ocr_confidence_mapping_stays_below_native_text():
    """识别结果不可能比原生文字层更可信，映射必须封顶。"""
    from app.services.extraction import _ocr_confidence

    good = make_result("a", confidence=0.99)
    poor = make_result("a", confidence=0.62)

    assert _ocr_confidence(good) == 84
    assert _ocr_confidence(good) < 92  # 纯文本是 92
    assert _ocr_confidence(poor) < 60
    assert _ocr_confidence(None) == 40


# ---------------------------------------------------------------- 能力上报


def test_describe_reports_missing_dependency(monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: False)
    info = ocr.describe("ch")

    assert info["available"] is False
    assert "未安装" in info["label"]
    # 提示里必须给出可执行的动作，而不是只说「不支持」
    assert "pip install" in info["hint"]


# ---------------------------------------------------------------- 管线接入


def test_image_without_ocr_dependency_is_reported_honestly(tmp_path: Path, monkeypatch):
    """没装 OCR 时必须如实说「没装」，不能悄悄把图片当已处理。"""
    monkeypatch.setattr(ocr, "available", lambda: False)
    image = tmp_path / "exhibit.png"
    _write_png(image)

    with pytest.raises(UnsupportedFileError) as excinfo:
        extract_sections(image)

    assert "OCR" in str(excinfo.value)


def test_image_goes_through_ocr_and_marks_metadata(tmp_path: Path, monkeypatch):
    image = tmp_path / "exhibit.png"
    _write_png(image)
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(
        ocr,
        "recognize",
        lambda *a, **k: make_result(
            "青花缠枝莲纹瓶，明代景德镇窑烧造。",
            "瓶身以缠枝莲为主题纹饰。",
            confidence=0.93,
        ),
    )

    sections = extract_sections(image)

    assert len(sections) == 1
    assert sections[0].ocr is True
    assert sections[0].ocr_confidence == pytest.approx(0.93)
    assert sections[0].confidence < 92
    assert "图片识别" in sections[0].locator


def test_scanned_pdf_uses_ocr_only_for_textless_pages(tmp_path: Path, monkeypatch):
    """混合型 PDF：文字页直接抽取，扫描页才识别。重复 OCR 既慢又会引入错字。"""
    from pypdf import PdfWriter

    pdf_path = tmp_path / "scan.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    with pdf_path.open("wb") as handle:
        writer.write(handle)

    called: list[int] = []

    def fake_pages(path, *, max_pages, page_filter, **_kwargs):
        called.extend(index + 1 for index in range(max_pages) if page_filter(index))
        return [(1, make_result("扫描页的文字内容。", confidence=0.9))]

    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "recognize_pdf_pages", fake_pages)

    sections = extract_sections(pdf_path)

    assert called == [1]
    assert sections[0].ocr is True
    assert "（图片识别）" in sections[0].locator
    assert sections[0].text.strip() == "扫描页的文字内容。"


def test_scanned_pdf_without_dependency_explains_what_to_install(tmp_path: Path, monkeypatch):
    from pypdf import PdfWriter

    pdf_path = tmp_path / "scan.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    with pdf_path.open("wb") as handle:
        writer.write(handle)

    monkeypatch.setattr(ocr, "available", lambda: False)

    with pytest.raises(EmptyDocumentError) as excinfo:
        extract_sections(pdf_path)

    assert "扫描件" in str(excinfo.value)
    assert "pip install" in str(excinfo.value)


def _write_png(path: Path) -> None:
    from PIL import Image

    Image.new("RGB", (320, 160), "white").save(path)
