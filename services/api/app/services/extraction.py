from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from docx import Document
from openpyxl import load_workbook
from pptx import Presentation
from pypdf import PdfReader

from app.config import Settings
from app.services import ocr

logger = logging.getLogger(__name__)

SUPPORTED_TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".csv",
    ".json",
    ".pdf",
    ".docx",
    ".xlsx",
    ".pptx",
}
# 图片交给 OCR；音视频仍需要 ASR 与关键帧，当前里程碑没接。
IMAGE_EXTENSIONS = ocr.IMAGE_EXTENSIONS
UNSUPPORTED_PROCESSABLE_EXTENSIONS = {
    ".gif",
    ".mp3",
    ".wav",
    ".m4a",
    ".flac",
    ".ogg",
    ".mp4",
    ".mov",
}
MAX_EXTRACTED_CHARS = 3_000_000
MAX_PDF_PAGES = 300


class UnsupportedFileError(Exception):
    pass


class EmptyDocumentError(Exception):
    pass


@dataclass(slots=True)
class ExtractedSection:
    title: str
    text: str
    locator: str
    confidence: int
    # 这一段是机器识别出来的，还是原生文字层。交付时必须能区分：
    # 识别内容允许有错字，原生文本不该有。
    ocr: bool = False
    ocr_confidence: float | None = None


def _clean(text: str) -> str:
    lines = [line.rstrip() for line in text.replace("\x00", "").splitlines()]
    cleaned: list[str] = []
    blank = False
    for line in lines:
        is_blank = not line.strip()
        if is_blank and blank:
            continue
        cleaned.append(line)
        blank = is_blank
    return "\n".join(cleaned).strip()


def _read_text_file(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _pdf_sections(path: Path, settings: Settings | None = None) -> list[ExtractedSection]:
    """抽取 PDF 正文。

    扫描件没有文字层，`extract_text()` 返回空 —— 这时才渲染成图片做 OCR。
    混合型 PDF（正文是文字层、插图页是扫描）按页判断，只对空白页识别，
    既省时间也避免把已经有准确文字层的页面换成带错字的识别结果。
    """
    reader = PdfReader(str(path))
    page_texts: dict[int, str] = {}
    for index, page in enumerate(reader.pages[:MAX_PDF_PAGES], start=1):
        page_texts[index] = _clean(page.extract_text() or "")

    scanned = [index for index, text in page_texts.items() if not text.strip()]
    recognized = _ocr_pdf_pages(path, scanned, settings)

    sections: list[ExtractedSection] = []
    for index, text in page_texts.items():
        if text.strip():
            first_line = next(
                (line.strip("# ").strip() for line in text.splitlines() if line.strip()), ""
            )
            sections.append(
                ExtractedSection(
                    title=first_line[:80] or f"第 {index} 页",
                    text=text,
                    locator=f"第 {index} 页",
                    confidence=78,
                )
            )
            continue

        result = recognized.get(index)
        body = "\n\n".join(result.paragraphs()) if result else ""
        if not body:
            continue
        sections.append(
            ExtractedSection(
                title=body.splitlines()[0][:80] or f"第 {index} 页",
                text=body,
                locator=f"第 {index} 页（图片识别）",
                confidence=_ocr_confidence(result),
                ocr=True,
                ocr_confidence=result.mean_confidence if result else None,
            )
        )

    if not sections and scanned:
        raise EmptyDocumentError(_scanned_hint(settings))
    return sections


def _ocr_usable(settings: Settings | None) -> bool:
    if settings is not None and not settings.ocr_enabled:
        return False
    return ocr.available()


def _scanned_hint(settings: Settings | None) -> str:
    if not _ocr_usable(settings):
        return (
            "这份文件是扫描件，没有文字层。识别扫描件需要 OCR 组件，"
            "当前环境未安装：pip install -e \"services/api[ocr]\""
        )
    return "扫描件经过识别后没有取得可用文字，可能图片过于模糊或分辨率过低。"


def _ocr_confidence(result: ocr.OcrResult | None) -> int:
    """把 OCR 平均置信度映射成单元置信度。

    识别文字不可能比原生文字层更可靠（原生 PDF 是 78、纯文本是 92），
    所以这里封顶 85，留出「需要人工抽查」的语义差值，而不是让 OCR
    结果看起来和原文一样可信。
    """
    if result is None or not result.lines:
        return 40
    return max(35, min(85, round(result.mean_confidence * 85)))


def _ocr_pdf_pages(
    path: Path,
    pages: list[int],
    settings: Settings | None,
) -> dict[int, ocr.OcrResult]:
    """只对需要识别的页做 OCR，失败时返回已成功的部分，不让整份文件失败。"""
    if not pages:
        return {}
    if not _ocr_usable(settings):
        return {}

    max_pages = settings.ocr_max_pages if settings else 40
    selected = set(pages[:max_pages])
    try:
        results = ocr.recognize_pdf_pages(
            path,
            lang=settings.ocr_lang if settings else "ch",
            cache_dir=(settings.data_dir / "ocr-cache") if settings else Path("./data/ocr-cache"),
            min_confidence=settings.ocr_min_confidence if settings else 0.5,
            dpi=settings.ocr_pdf_dpi if settings else 200,
            max_pages=max(pages),
            page_filter=lambda index: (index + 1) in selected,
        )
    except ocr.OcrUnavailableError as exc:
        raise UnsupportedFileError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.warning("PDF 图片识别失败：%s", exc)
        return {}

    if len(pages) > max_pages:
        logger.warning(
            "PDF 共 %d 页需要识别，本次只处理前 %d 页（OCR_MAX_PAGES）", len(pages), max_pages
        )
    return {page: result for page, result in results}


def _image_sections(path: Path, settings: Settings | None = None) -> list[ExtractedSection]:
    """整幅图片识别。展陈照片、教材翻拍页都走这条路。"""
    if not _ocr_usable(settings):
        raise UnsupportedFileError(
            "图片需要 OCR 才能处理，当前环境未安装 OCR 组件：pip install -e \"services/api[ocr]\""
        )
    try:
        image = ocr.read_image(path)
        result = ocr.recognize(
            image,
            lang=settings.ocr_lang if settings else "ch",
            cache_dir=(settings.data_dir / "ocr-cache") if settings else Path("./data/ocr-cache"),
            min_confidence=settings.ocr_min_confidence if settings else 0.5,
        )
    except ocr.OcrUnavailableError as exc:
        raise UnsupportedFileError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise UnsupportedFileError(f"图片识别失败：{exc}") from exc

    body = "\n\n".join(result.paragraphs())
    if not body:
        raise EmptyDocumentError(
            "图片中没有识别到文字。如果图片以插图为主，需要人工补充文字说明。"
        )
    return [
        ExtractedSection(
            title=body.splitlines()[0][:80] or path.stem,
            text=body,
            locator=f"图片识别（{len(result.lines)} 行，丢弃 {result.dropped} 行低置信度内容）",
            confidence=_ocr_confidence(result),
            ocr=True,
            ocr_confidence=result.mean_confidence,
        )
    ]


def _docx_sections(path: Path) -> list[ExtractedSection]:
    document = Document(str(path))
    parts: list[str] = [paragraph.text for paragraph in document.paragraphs if paragraph.text.strip()]
    for table_index, table in enumerate(document.tables, start=1):
        rows: list[str] = []
        for row in table.rows:
            cells = [_clean(cell.text).replace("\n", " ") for cell in row.cells]
            if any(cells):
                rows.append(" | ".join(cells))
        if rows:
            parts.append(f"表格 {table_index}\n" + "\n".join(rows))
    text = _clean("\n\n".join(parts))
    if not text:
        return []
    return [
        ExtractedSection(
            title=path.stem,
            text=text,
            locator="文档正文",
            confidence=88,
        )
    ]


def _xlsx_sections(path: Path) -> list[ExtractedSection]:
    workbook = load_workbook(str(path), read_only=True, data_only=True)
    sections: list[ExtractedSection] = []
    try:
        for sheet in workbook.worksheets:
            rows: list[str] = []
            for row in sheet.iter_rows(values_only=True):
                values = ["" if value is None else str(value) for value in row]
                if any(value.strip() for value in values):
                    rows.append(" | ".join(values).rstrip(" |"))
                if len(rows) >= 5000:
                    break
            text = _clean("\n".join(rows))
            if text:
                sections.append(
                    ExtractedSection(
                        title=sheet.title,
                        text=f"工作表：{sheet.title}\n{text}",
                        locator=f"工作表 {sheet.title}",
                        confidence=90,
                    )
                )
    finally:
        workbook.close()
    return sections


def _pptx_sections(path: Path) -> list[ExtractedSection]:
    presentation = Presentation(str(path))
    sections: list[ExtractedSection] = []
    for index, slide in enumerate(presentation.slides, start=1):
        texts: list[str] = []
        for shape in slide.shapes:
            if hasattr(shape, "text") and shape.text.strip():
                texts.append(shape.text.strip())
        text = _clean("\n".join(texts))
        if text:
            title = texts[0].splitlines()[0][:80] if texts else f"幻灯片 {index}"
            sections.append(
                ExtractedSection(
                    title=title,
                    text=text,
                    locator=f"第 {index} 张幻灯片",
                    confidence=84,
                )
            )
    return sections


def extract_sections(path: Path, settings: Settings | None = None) -> list[ExtractedSection]:
    suffix = path.suffix.lower()
    if suffix in IMAGE_EXTENSIONS:
        sections = _image_sections(path, settings)
    elif suffix in UNSUPPORTED_PROCESSABLE_EXTENSIONS:
        raise UnsupportedFileError("音频和视频需要语音转写或多模态模型，当前里程碑尚未配置相关处理器")
    elif suffix not in SUPPORTED_TEXT_EXTENSIONS:
        raise UnsupportedFileError(f"暂不支持 {suffix or '未知'} 格式")
    elif suffix == ".pdf":
        sections = _pdf_sections(path, settings)
    elif suffix == ".docx":
        sections = _docx_sections(path)
    elif suffix == ".xlsx":
        sections = _xlsx_sections(path)
    elif suffix == ".pptx":
        sections = _pptx_sections(path)
    else:
        text = _clean(_read_text_file(path))
        sections = [
            ExtractedSection(
                title=path.stem,
                text=text,
                locator="文件正文",
                confidence=92,
            )
        ] if text else []

    total_chars = 0
    limited: list[ExtractedSection] = []
    for section in sections:
        if total_chars >= MAX_EXTRACTED_CHARS:
            break
        remaining = MAX_EXTRACTED_CHARS - total_chars
        if len(section.text) > remaining:
            section.text = section.text[:remaining]
        total_chars += len(section.text)
        limited.append(section)

    if not limited or not any(section.text.strip() for section in limited):
        raise EmptyDocumentError("未能从文件中提取到可处理文字，可能是扫描件或空文件")
    return limited
