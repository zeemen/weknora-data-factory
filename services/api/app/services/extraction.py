from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from docx import Document
from openpyxl import load_workbook
from pptx import Presentation
from pypdf import PdfReader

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
UNSUPPORTED_PROCESSABLE_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".mp3",
    ".wav",
    ".m4a",
    ".flac",
    ".ogg",
    ".mp4",
    ".mov",
}
MAX_EXTRACTED_CHARS = 3_000_000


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


def _pdf_sections(path: Path) -> list[ExtractedSection]:
    reader = PdfReader(str(path))
    sections: list[ExtractedSection] = []
    for index, page in enumerate(reader.pages[:300], start=1):
        text = _clean(page.extract_text() or "")
        if not text:
            continue
        first_line = next((line.strip("# ").strip() for line in text.splitlines() if line.strip()), "")
        sections.append(
            ExtractedSection(
                title=first_line[:80] or f"第 {index} 页",
                text=text,
                locator=f"第 {index} 页",
                confidence=78,
            )
        )
    return sections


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


def extract_sections(path: Path) -> list[ExtractedSection]:
    suffix = path.suffix.lower()
    if suffix in UNSUPPORTED_PROCESSABLE_EXTENSIONS:
        raise UnsupportedFileError("该资料需要 OCR、语音转写或多模态模型，当前里程碑尚未配置相关处理器")
    if suffix not in SUPPORTED_TEXT_EXTENSIONS:
        raise UnsupportedFileError(f"暂不支持 {suffix or '未知'} 格式")

    if suffix == ".pdf":
        sections = _pdf_sections(path)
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
