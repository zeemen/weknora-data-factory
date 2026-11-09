from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from docx import Document
from openpyxl import load_workbook
from pptx import Presentation
from pypdf import PdfReader

from app.config import Settings
from app.services import asr, ocr, unlimited_ocr, video, vision
from app.services.compute import resolve_ocr_mode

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
# 图片交给 OCR，音频交给语音转写，视频两样都要（音轨转写 + 关键帧识别）。
IMAGE_EXTENSIONS = ocr.IMAGE_EXTENSIONS
AUDIO_EXTENSIONS = asr.AUDIO_EXTENSIONS
VIDEO_EXTENSIONS = video.VIDEO_EXTENSIONS
# 动图既没有音轨也没有稳定的文字版面：逐帧识别出来的是同一幅画的重复，
# 建成知识单元只会刷屏。保留在可上传范围内，处理时如实说明原因。
UNSUPPORTED_PROCESSABLE_EXTENSIONS = {".gif"}
MAX_EXTRACTED_CHARS = 3_000_000
MAX_PDF_PAGES = 300
# 视频画面里低于这个长度的识别结果基本是台标、水印或噪点，不是知识。
# 门槛卡在 4 个字：展板上的「参观提示」「禁止拍照」这类短标题也是要交付的内容。
VIDEO_FRAME_MIN_CHARS = 4
# 跨帧重复出现、且短于这个长度的段落，判为水印/台标/固定页脚，直接丢掉。
WATERMARK_MAX_CHARS = 40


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
    # 识别引擎。PaddleOCR 给逐字结果，云端 Unlimited-OCR 给重排后的结构化正文，
    # 两者的可信度不是一回事，交付后必须能分开追溯。
    ocr_engine: str = "paddleocr"
    # 语音转写的证据：引擎、模型、语种、平均置信度与这段时间区间。
    # Agent 引用时要能知道「这句是从录音里听出来的」，听错是可能的。
    asr: dict[str, Any] | None = None
    # 视觉模型对整幅图的理解（kind/description/model）。描述是模型生成的，
    # 只进 metadata 附注与界面展示，绝不混进可交付正文。
    vision: dict[str, Any] | None = None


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


def _leading_title(text: str) -> str:
    """取一段正文的标题：优先 Markdown 标题行，否则第一行非空白行。

    文字型 PDF 抽到的是带 `#` 层级与表格的 Markdown，标题行比「第一行前 80 字」
    准得多；纯文本页没有标题行，退回首行。
    """
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip()[:80]
        return stripped[:80]
    return ""


def _read_text_file(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _inspector_module():
    """懒加载 pdf-inspector；没装时返回 None，调用方退回到 pypdf。

    放在模块顶层 import 会因为不是所有部署都装它（尽管它是轻量纯 CPU wheel）
    而拖慢启动；这里本地导入，缺失也不影响服务起来。
    """
    try:
        import pdf_inspector  # type: ignore
    except Exception:  # noqa: BLE001
        return None
    return pdf_inspector


def _pypdf_pdf_texts(path: Path) -> tuple[dict[int, str], list[int]]:
    """用 pypdf 抽文字层。文字层为空即视为需要识别的「扫描页」。"""
    reader = PdfReader(str(path))
    page_texts: dict[int, str] = {}
    for index, page in enumerate(reader.pages[:MAX_PDF_PAGES], start=1):
        page_texts[index] = _clean(page.extract_text() or "")
    scanned = [index for index, text in page_texts.items() if not text.strip()]
    return page_texts, scanned


def _inspector_pdf_texts(path: Path) -> tuple[dict[int, str], list[int]]:
    """用 pdf-inspector 抽文字层，并标出「文字层读不全」的页。

    比 pypdf 多三件事：还原标题层级 / 表格 / 多栏阅读顺序；用 `needs_ocr`
    标记 CID 乱码、编码缺失、插图型页面 —— 这些 pypdf 只会吐出一串乱码或
    半截字，却仍算「非空文字层」，会被错误地当成可信原文。
    """
    pi = _inspector_module()
    assert pi is not None
    result = pi.extract_pages_markdown(str(path))
    page_texts: dict[int, str] = {}
    scanned: list[int] = []
    for page in result.pages:
        index = page.page + 1
        markdown = (page.markdown or "").strip()
        # 被判定为文字层读不全（扫描、乱码、缺编码）：交还 OCR，而不是把残缺
        # 原文当成可信文字层交付给 Agent。
        if page.needs_ocr or not markdown:
            scanned.append(index)
            page_texts[index] = ""
        else:
            page_texts[index] = markdown
    return page_texts, scanned


def _pdf_sections(path: Path, settings: Settings | None = None) -> list[ExtractedSection]:
    """抽取 PDF 正文。

    扫描件没有文字层，要渲染成图片做 OCR。混合型 PDF（正文是文字层、插图页
    是扫描）按页判断，只对读不全的页识别，既省时间也避免把已经有准确文字层
    的页面换成带错字的识别结果。

    文字层抽取默认走 pypdf（`PDF_EXTRACTOR=pypdf`）；`pdf_inspector` 模式额外
    还原标题层级、表格与阅读顺序，并用 `needs_ocr` 更准地判断哪些页要送 OCR。
    """
    if (
        settings is not None
        and settings.pdf_extractor == "pdf_inspector"
        and _inspector_module() is not None
    ):
        page_texts, scanned = _inspector_pdf_texts(path)
    else:
        page_texts, scanned = _pypdf_pdf_texts(path)
    # 两种顺序，取决于部署形态：
    #   local_first —— 本地先识别（免费、不出网），只把识别得不够好的页升级到云端；
    #   auto/cloud —— 云端一次解析整份文档并按页返回结构，本地只补它没覆盖的页。
    # 反过来做（云端先跑再本地）等于把已经识别好的页再识别一遍，成本和等待都翻倍。
    cloud: dict[int, ExtractedSection] = {}
    cloud_error: str | None = None
    if _engine_mode(settings) == "local_first":
        recognized = _ocr_pdf_pages(path, scanned, settings)
        weak = [index for index in scanned if _weak_page(recognized.get(index), settings)]
        if weak:
            cloud, cloud_error = _cloud_pdf_pages(path, weak, settings)
    else:
        cloud, cloud_error = _cloud_pdf_pages(path, scanned, settings)
        recognized = _ocr_pdf_pages(
            path, [index for index in scanned if index not in cloud], settings
        )

    sections: list[ExtractedSection] = []
    for index, text in page_texts.items():
        if text.strip():
            sections.append(
                ExtractedSection(
                    title=_leading_title(text) or f"第 {index} 页",
                    text=text,
                    locator=f"第 {index} 页",
                    confidence=78,
                )
            )
            continue

        if index in cloud:
            sections.append(cloud[index])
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
        raise EmptyDocumentError(_scanned_hint(settings, cloud_error))
    return sections


def _engine_mode(settings: Settings | None) -> str:
    """兼容包装：OCR 引擎模式统一由 compute.resolve_ocr_mode 判定。"""
    return resolve_ocr_mode(settings)


def _weak_page(result: ocr.OcrResult | None, settings: Settings | None) -> bool:
    """这一页本地识别得够不够用。够用就不花钱送云端 —— 这是省成本的关键判据。"""
    if result is None or not result.lines:
        return True
    min_chars = settings.ocr_escalate_min_chars if settings else 80
    threshold = settings.ocr_escalate_confidence if settings else 0.72
    text = "".join(line.text for line in result.lines).strip()
    return len(text) < min_chars or result.mean_confidence < threshold


def _weak_section(section: ExtractedSection, settings: Settings | None) -> bool:
    """同 `_weak_page`，用在一整张图片上。"""
    min_chars = settings.ocr_escalate_min_chars if settings else 80
    threshold = settings.ocr_escalate_confidence if settings else 0.72
    mean = section.ocr_confidence if section.ocr_confidence is not None else 1.0
    return len(section.text.strip()) < min_chars or mean < threshold


def _ocr_usable(settings: Settings | None) -> bool:
    if settings is not None and not settings.ocr_enabled:
        return False
    return ocr.available()


def _local_ocr_usable(settings: Settings | None) -> bool:
    """本地引擎是否可用。

    与 `_usable` 的区别只在云端：`OCR_ENGINE=unlimited` 时上层可以完全不装
    PaddleOCR，但视频关键帧仍要逐帧读画面 —— 那种场景下必须老老实实说
    「画面读不了」，而不是假装读了。
    """
    if settings is not None and not settings.ocr_enabled:
        return False
    return ocr.available()


def _unlimited_usable(settings: Settings | None) -> bool:
    if settings is None or not settings.ocr_enabled:
        return False
    if _engine_mode(settings) == "local":
        return False
    return unlimited_ocr.available(settings)


def _cloud_pdf_pages(
    path: Path,
    pages: list[int],
    settings: Settings | None,
) -> tuple[dict[int, ExtractedSection], str | None]:
    """把没有文字层的页交给云端解析。返回值第二项是失败原因，用于如实告知用户。

    整份文件一次提交，只指定需要识别的页（`page_filter` 从 0 开始）：
    这样既有文字层的页不用重复付费，跨页接续的段落又能在同一次请求里合并。
    """
    if not pages or settings is None or not _unlimited_usable(settings):
        return {}, None

    max_pages = settings.ocr_max_pages
    selected = pages[:max_pages]
    if len(pages) > max_pages:
        logger.warning(
            "PDF 共 %d 页需要识别，本次只处理前 %d 页（OCR_MAX_PAGES）", len(pages), max_pages
        )

    try:
        document = unlimited_ocr.parse_file(
            path,
            settings,
            page_filter=[page - 1 for page in selected],
            cache_dir=settings.data_dir / "ocr-cache",
        )
    except unlimited_ocr.UnlimitedOcrError as exc:
        # 云端失败不能把整份文件判死：回退本地引擎，能力差异如实体现在 locator 上。
        logger.warning("云端识别失败，回退本地 OCR：%s", exc)
        return {}, str(exc)

    wanted = set(selected)
    sections: dict[int, ExtractedSection] = {}
    for page in document.pages:
        if page.page_num not in wanted:
            continue
        body = page.markdown().strip()
        if not body:
            continue
        sections[page.page_num] = ExtractedSection(
            title=_cloud_title(body) or f"第 {page.page_num} 页",
            text=body,
            locator=f"第 {page.page_num} 页（云端识别）",
            confidence=unlimited_ocr.DEFAULT_CONFIDENCE,
            ocr=True,
            ocr_confidence=None,
            ocr_engine=unlimited_ocr.ENGINE,
        )
    return sections, None


def _cloud_file_section(
    path: Path, settings: Settings | None, *, kind_label: str
) -> tuple[ExtractedSection | None, str | None]:
    """整份文件交给云端解析，合成一个 section。第二项是失败原因。

    图片走这条路；PDF 只有在云端没给结构化结果时才用它 —— 这时候给不出页码，
    只能说明「整份文件」。宁可定位粗一点，也不要编一个假页码让 Agent 引用错来源。
    """
    if settings is None or not _unlimited_usable(settings):
        return None, None
    try:
        document = unlimited_ocr.parse_file(
            path, settings, cache_dir=settings.data_dir / "ocr-cache"
        )
    except unlimited_ocr.UnlimitedOcrError as exc:
        logger.warning("云端识别失败，回退本地 OCR：%s", exc)
        return None, str(exc)

    if document.pages:
        body = "\n\n".join(page.markdown() for page in document.pages if page.markdown().strip())
    else:
        body = (document.whole_markdown or "").strip()
    if not body:
        return None, "云端接口返回成功，但结果里没有可用的文字"

    pages = max(document.page_count, len(document.pages), 1)
    locator = f"{kind_label}（云端识别）" if pages <= 1 else f"{kind_label}（云端识别，{pages} 页）"
    section = ExtractedSection(
        title=_cloud_title(body) or path.stem,
        text=body,
        locator=locator,
        confidence=unlimited_ocr.DEFAULT_CONFIDENCE,
        ocr=True,
        ocr_confidence=None,
        ocr_engine=unlimited_ocr.ENGINE,
    )
    return section, None


def _cloud_title(body: str) -> str:
    """取第一个标题行。云端结果带 # 层级，比「第一行前 80 字」准确得多。"""
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip()[:80]
        return stripped[:80]
    return ""


def _scanned_hint(settings: Settings | None, cloud_error: str | None = None) -> str:
    if cloud_error:
        # 云端已配置但这次真的失败了：必须把失败原因说出来，
        # 否则用户会以为是自己原件太糊，白折腾一轮。
        tail = (
            "本地 OCR 也没有取得可用文字。"
            if _ocr_usable(settings)
            else "本地 OCR 组件也未安装：pip install -e \"services/api[ocr]\""
        )
        return f"扫描件没有文字层，云端识别失败：{cloud_error}。{tail}"
    if _unlimited_usable(settings) or _ocr_usable(settings):
        return "扫描件经过识别后没有取得可用文字，可能图片过于模糊或分辨率过低。"
    if settings is not None and settings.local_only:
        return (
            "这份文件是扫描件，没有文字层。当前 LOCAL_ONLY=true，云端识别不会发起请求；"
            "本地引擎也未安装：pip install -e \"services/api[ocr]\""
        )
    if settings is not None and _engine_mode(settings) != "local":
        return (
            "这份文件是扫描件，没有文字层。识别扫描件需要 OCR："
            "云端引擎尚未配置（BAIDU_OCR_API_KEY / BAIDU_OCR_SECRET_KEY），"
            "本地引擎也未安装（pip install -e \"services/api[ocr]\"）。"
        )
    return (
        "这份文件是扫描件，没有文字层。识别扫描件需要 OCR 组件，"
        "当前环境未安装：pip install -e \"services/api[ocr]\""
    )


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


def _vision_note(
    path: Path, settings: Settings | None, *, hint: str = ""
) -> dict[str, Any] | None:
    """让视觉模型看一眼整幅图。失败只记日志，绝不影响识别主流程。"""
    if settings is None or not vision.describe_available(settings):
        return None
    client = vision.build_client(settings)
    if client is None:
        return None
    try:
        report = client.describe(path, hint=hint)
    except vision.VisionError as exc:
        logger.warning("视觉模型描述失败（忽略，不影响文字识别）：%s", exc)
        return None
    return vision.metadata_from(report)


def _local_image_section(path: Path, settings: Settings | None) -> ExtractedSection | None:
    """本地引擎识别一张图。拿不到文字返回 None，由调用方决定下一步。"""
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
        return None
    return ExtractedSection(
        title=body.splitlines()[0][:80] or path.stem,
        text=body,
        locator=f"图片识别（{len(result.lines)} 行，丢弃 {result.dropped} 行低置信度内容）",
        confidence=_ocr_confidence(result),
        ocr=True,
        ocr_confidence=result.mean_confidence,
    )


def _vision_only_section(path: Path, settings: Settings | None) -> list[ExtractedSection]:
    """图里捞不出字时的兜底：让视觉模型描述画面，作为待确认单元。

    几何图、受力图、装置图常常只有零星标注 —— 没有文字不代表没有知识，
    但这段正文是模型写的，所以置信度封顶 60、来源标注「需人工确认」。
    """
    note = _vision_note(path, settings)
    if note and note.get("kind") in {"diagram", "mixed"}:
        description = str(note["description"]).strip()
        first_sentence = description.split("。")[0]
        return [
            ExtractedSection(
                title=first_sentence[:40] or path.stem,
                text=description,
                locator="画面理解（视觉模型描述，需人工确认）",
                confidence=min(60, int(note.get("confidence") or 55)),
                ocr=False,
                vision=note,
            )
        ]
    raise EmptyDocumentError("图片中没有识别到文字。如果图片以插图为主，需要人工补充文字说明。")


def _image_sections(path: Path, settings: Settings | None = None) -> list[ExtractedSection]:
    """整幅图片识别。展陈照片、教材翻拍页都走这条路。

    两种顺序，取决于部署形态：

    * ``local_first``：本地先识别（免费、不出网），只有这一张图「字数太少或
      平均置信度偏低」时才升级到云端。省下的正是云端按页计费的部分。
    * ``auto`` / ``cloud``：云端优先 —— 教材翻拍页上的公式和表格是本地逐行
      引擎最读不准的地方，序号与分式常被拆成散字；云端不可用时再落本地。
    """
    if _engine_mode(settings) == "local_first" and _ocr_usable(settings):
        try:
            section = _local_image_section(path, settings)
        except UnsupportedFileError as exc:
            # 本地读不出这张图（损坏、格式怪、组件加载失败）不该把资料判死：
            # 云端识别往往还能救回来，救不回来时再如实报错。
            logger.warning("本地识别失败，改走云端：%s", exc)
            section = None
        if section is not None and not _weak_section(section, settings):
            section.vision = _vision_note(path, settings, hint=section.title)
            return [section]

        # 本地没读出字，或读得不够好：这一张图才值得花钱送云端。
        cloud, cloud_error = _cloud_file_section(path, settings, kind_label="图片识别")
        if cloud is not None:
            cloud.vision = _vision_note(path, settings, hint=cloud.title)
            return [cloud]
        if section is not None:
            section.vision = _vision_note(path, settings, hint=section.title)
            return [section]
        if cloud_error:
            logger.warning("本地识别不足后升级云端仍失败：%s", cloud_error)
        return _vision_only_section(path, settings)

    cloud, cloud_error = _cloud_file_section(path, settings, kind_label="图片识别")
    if cloud is not None:
        # 云端给了正文，视觉模型再补一张「图在画什么」的附注；
        # 学科资料里公式之外的图形结构（辅助线、受力方向、装置连接）只有它能说清。
        cloud.vision = _vision_note(path, settings, hint=cloud.title)
        return [cloud]

    if not _ocr_usable(settings):
        if cloud_error:
            raise UnsupportedFileError(
                f"图片识别失败：{cloud_error}。"
                "本地 OCR 组件也未安装：pip install -e \"services/api[ocr]\""
            )
        if settings is not None and settings.local_only:
            raise UnsupportedFileError(
                "图片需要 OCR 才能处理。当前 LOCAL_ONLY=true，云端识别不会发起任何请求；"
                "请安装本地组件：pip install -e \"services/api[ocr]\""
            )
        raise UnsupportedFileError(
            "图片需要 OCR 才能处理。当前既没有配置云端识别"
            "（BAIDU_OCR_API_KEY / BAIDU_OCR_SECRET_KEY），也没有安装本地组件："
            "pip install -e \"services/api[ocr]\""
        )

    section = _local_image_section(path, settings)
    if section is None:
        return _vision_only_section(path, settings)
    section.vision = _vision_note(path, settings, hint=section.title)
    return [section]


def _video_ocr_hint(settings: Settings | None) -> str:
    """视频画面为什么不用云端引擎：一帧一次远程调用，24 帧要等好几分钟。"""
    if _unlimited_usable(settings) and not ocr.available():
        return (
            "视频画面走的是一帧一次识别，逐帧调用云端接口太慢，"
            "所以只支持本地 OCR 组件；当前未安装，画面上的文字读不出来。"
        )
    return "读取视频画面上的文字需要 OCR 组件，当前环境未安装。"


def _asr_usable(settings: Settings | None) -> bool:
    if settings is not None and not settings.asr_enabled:
        return False
    return asr.available()


def _asr_hint(settings: Settings | None) -> str:
    """告诉用户到底缺什么。只说「不支持」等于什么都没说。"""
    if settings is not None and not settings.asr_enabled:
        return "语音转写已关闭（ASR_ENABLED=false），这份音视频里的语音不会被整理成文字。"
    return (
        "音频与视频需要语音转写组件，当前环境未安装："
        "pip install -e \"services/api[asr]\""
    )


def _asr_confidence(mean: float) -> int:
    """把转写平均置信度映射成单元置信度。

    转写不可能比原生文字层更可靠（纯文本 92、PDF 文字层 78），封顶 86，
    留出「需要人工听一遍」的语义差，而不是让录音听起来和原文一样可信。
    """
    if mean <= 0:
        return 40
    return max(35, min(86, round(mean * 100)))


def _title_from_transcript(segments: list[asr.AsrSegment]) -> str:
    """用第一句话做标题，过长截断。

    转写没有标题这一层信息，硬编一个「音频片段 3」对读者毫无用处；
    取第一句至少能看出这段在讲什么。
    """
    text = segments[0].text.strip() if segments else ""
    text = text.strip("，。、；：！？,.;:!?…—\"“”‘’ ")
    if not text:
        return "语音片段"
    return text[:24] + ("…" if len(text) > 24 else "")


def _transcribe_sections(
    path: Path,
    settings: Settings | None,
    *,
    prefix: str,
    kind: str,
    hint: str | None = None,
) -> list[ExtractedSection]:
    """跑一次转写，按停顿与长度分组，每组一个知识单元。"""
    transcript = asr.transcribe(
        path,
        model=settings.asr_model if settings else asr.DEFAULT_MODEL,
        device=settings.asr_device if settings else asr.DEFAULT_DEVICE,
        compute_type=settings.asr_compute_type if settings else asr.DEFAULT_COMPUTE_TYPE,
        language=settings.asr_language if settings else asr.DEFAULT_LANGUAGE,
        beam_size=settings.asr_beam_size if settings else asr.DEFAULT_BEAM_SIZE,
        vad_filter=settings.asr_vad_filter if settings else True,
        cache_dir=(settings.data_dir / "asr-cache") if settings else Path("./data/asr-cache"),
        max_seconds=settings.asr_max_seconds if settings else asr.DEFAULT_MAX_SECONDS,
        min_confidence=settings.asr_min_confidence if settings else asr.DEFAULT_MIN_CONFIDENCE,
        initial_prompt=hint,
    )
    sections: list[ExtractedSection] = []
    for group in asr.group_segments(transcript.segments):
        body = "\n\n".join(asr.paragraphs(group))
        if not body.strip():
            continue
        mean = sum(segment.confidence for segment in group) / len(group)
        start, end = group[0].start, group[-1].end
        sections.append(
            ExtractedSection(
                title=_title_from_transcript(group),
                text=body,
                locator=(
                    f"{prefix} {asr.timestamp(start)}–{asr.timestamp(end)}（语音转写）"
                ),
                confidence=_asr_confidence(mean),
                asr={
                    "engine": "faster-whisper",
                    "model": asr.model_label(transcript.model),
                    "language": transcript.language,
                    "mean_confidence": round(mean, 3),
                    "start_seconds": round(start, 1),
                    "end_seconds": round(end, 1),
                    "kind": kind,
                },
            )
        )
    return sections


def _audio_sections(
    path: Path, settings: Settings | None = None, *, hint: str | None = None
) -> list[ExtractedSection]:
    """纯音频：一整段录音转成按时间分段的讲解词。"""
    if not _asr_usable(settings):
        raise UnsupportedFileError(_asr_hint(settings))
    try:
        sections = _transcribe_sections(path, settings, prefix="音频", kind="audio", hint=hint)
    except asr.AsrUnavailableError as exc:
        raise UnsupportedFileError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise UnsupportedFileError(f"语音转写失败：{exc}") from exc

    if not sections:
        raise EmptyDocumentError(
            "这段音频里没有识别到可用的人声。如果只有背景音乐或环境噪音，需要人工补充文字说明。"
        )
    return sections


def _normalize_for_dedupe(text: str) -> str:
    return "".join(
        char for char in text.lower() if not char.isspace() and char not in "，。、；：！？,.;:!?…—"
    )


def _video_frame_sections(
    path: Path, settings: Settings | None = None
) -> list[ExtractedSection]:
    """画面文字：按场景变化抽帧后逐帧识别。

    同一个台标、同一行固定页脚会在每一帧里重复，所以先统计「哪些段落跨帧出现」，
    把这些短段落当水印去掉，再按帧建单元 —— 否则一个知识库会被同一句
    「知识加工台」刷满，真正的展品名反而被挤下去。
    """
    frames = video.keyframes(
        path,
        max_frames=settings.video_keyframe_max if settings else 24,
        threshold=settings.video_keyframe_threshold if settings else 0.12,
        min_gap_seconds=settings.video_keyframe_min_gap_seconds if settings else 2.0,
        sample_seconds=settings.video_sample_seconds if settings else 1.0,
        max_seconds=settings.video_max_seconds if settings else 1800,
    )
    recognized: list[tuple[float, list[str], ocr.OcrResult]] = []
    for frame in frames:
        try:
            result = ocr.recognize(
                frame.image,
                lang=settings.ocr_lang if settings else "ch",
                cache_dir=(settings.data_dir / "ocr-cache") if settings else Path("./data/ocr-cache"),
                min_confidence=settings.ocr_min_confidence if settings else 0.5,
            )
        except ocr.OcrUnavailableError as exc:
            raise UnsupportedFileError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            logger.warning("视频画面识别失败（%s）：%s", asr.timestamp(frame.seconds), exc)
            continue
        blocks = [block for block in result.paragraphs() if block.strip()]
        if blocks:
            recognized.append((frame.seconds, blocks, result))

    frame_counts: Counter[str] = Counter(
        _normalize_for_dedupe(block) for _, blocks, _ in recognized for block in blocks
    )

    sections: list[ExtractedSection] = []
    seen: list[str] = []
    for seconds, blocks, result in recognized:
        kept = [
            block
            for block in blocks
            if not (
                frame_counts[_normalize_for_dedupe(block)] > 1
                and len(block) <= WATERMARK_MAX_CHARS
            )
        ]
        body = "\n\n".join(kept)
        key = _normalize_for_dedupe(body)
        if len(key) < VIDEO_FRAME_MIN_CHARS:
            continue
        # 同一帧内容包含在更早的帧里（例如只多了一行小字），不重复建单元。
        if any(key in existing or existing in key for existing in seen):
            continue
        seen.append(key)
        sections.append(
            ExtractedSection(
                title=body.splitlines()[0][:80] or f"视频画面 {asr.timestamp(seconds)}",
                text=body,
                locator=f"视频画面 {asr.timestamp(seconds)}（图片识别）",
                confidence=_ocr_confidence(result),
                ocr=True,
                ocr_confidence=result.mean_confidence,
            )
        )

    if not sections and recognized:
        # 整段视频只有同一屏内容：那不是水印，是这段视频唯一的画面，必须留下。
        seconds, blocks, result = recognized[0]
        body = "\n\n".join(blocks)
        sections.append(
            ExtractedSection(
                title=body.splitlines()[0][:80],
                text=body,
                locator=f"视频画面 {asr.timestamp(seconds)}（图片识别）",
                confidence=_ocr_confidence(result),
                ocr=True,
                ocr_confidence=result.mean_confidence,
            )
        )
    return sections


def _frame_hint(sections: list[ExtractedSection]) -> str:
    """用画面上的文字给语音转写当提示词。

    讲解视频里，展品名几乎总在画面上（展板标题、PPT 页眉），而讲解员念到它时
    录音里往往只有一个同音词。先看画面再听声音，等于给转写一本书的目录 ——
    「青花蝉之联纹瓶」就是靠这个纠正成「青花缠枝莲纹瓶」的。
    只取短行（标题、条目）：长句当提示词会被模型当成录音内容复述出来。
    """
    phrases: list[str] = []
    for section in sections:
        for line in section.text.splitlines():
            text = line.strip(" ·—-\t")
            if 2 <= len(text) <= 24:
                phrases.append(text)
    return "，".join(dict.fromkeys(phrases))[:80]


def _video_sections(
    path: Path, settings: Settings | None = None, *, hint: str | None = None
) -> list[ExtractedSection]:
    """视频：关键帧识别 + 音轨转写。

    为什么两路都要：讲解词说「大家看这幅图」，而被指的画在画面上 ——
    只有音轨会丢内容，只有画面又读不出讲解思路。两路各自带时间点，
    交付后 Agent 可以按时间对齐。

    顺序上先读画面再转语音：画面上的展品名/页标题是最可靠的专有名词来源，
    拿它当转写提示词，能救回一批同音字错误。交付时仍按时间顺序排，
    读者先看讲解词再看画面补充，符合听讲解的直觉。
    """
    try:
        info = video.probe(path)
    except video.MediaUnavailableError as exc:
        raise UnsupportedFileError(str(exc)) from exc

    frame_sections: list[ExtractedSection] = []
    notes: list[str] = []

    if info.has_video:
        if settings is not None and not settings.video_keyframes_enabled:
            notes.append("画面读取已关闭（VIDEO_KEYFRAMES_ENABLED=false）。")
        elif not _ocr_usable(settings):
            notes.append(_video_ocr_hint(settings))
        else:
            try:
                frame_sections = _video_frame_sections(path, settings)
            except UnsupportedFileError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("视频抽帧识别失败：%s", exc)
                notes.append(f"画面抽帧识别失败（{exc}）。")
    else:
        notes.append("这段视频没有画面流。")

    audio_sections: list[ExtractedSection] = []
    if info.has_audio:
        if _asr_usable(settings):
            media_hint = "，".join(
                part for part in (hint, _frame_hint(frame_sections)) if part
            )[:160]
            try:
                audio_sections = _transcribe_sections(
                    path,
                    settings,
                    prefix="视频语音",
                    kind="video",
                    hint=media_hint or None,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("视频语音转写失败：%s", exc)
                notes.append(f"视频语音转写失败（{exc}）。")
        else:
            notes.append(_asr_hint(settings))

    sections = audio_sections + frame_sections
    if not sections:
        detail = "".join(notes) or "没有从这段视频里取到可用文字。"
        raise EmptyDocumentError(f"{detail} 如果视频没有讲解语音、画面也没有文字，需要人工补充文字说明。")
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


def extract_sections(
    path: Path,
    settings: Settings | None = None,
    *,
    hint: str | None = None,
) -> list[ExtractedSection]:
    """抽取一份资料的文字。

    `hint` 是给语音转写的领域提示词（场馆名、学科、教材版本等专有名词），
    只对音频与视频生效。中文同音字太多，没有这几个词，「缠枝莲纹」会被
    听成「缠织莲文」—— 实测带上专有名词后基本能纠正回来。
    """
    suffix = path.suffix.lower()
    if suffix in IMAGE_EXTENSIONS:
        sections = _image_sections(path, settings)
    elif suffix in AUDIO_EXTENSIONS:
        sections = _audio_sections(path, settings, hint=hint)
    elif suffix in VIDEO_EXTENSIONS:
        sections = _video_sections(path, settings, hint=hint)
    elif suffix in UNSUPPORTED_PROCESSABLE_EXTENSIONS:
        raise UnsupportedFileError(
            "动图只有连续画面、没有稳定的文字版面，逐帧识别只会得到大量重复内容。"
            "需要文字说明的话，请截图成图片或整理成文档后上传。"
        )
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
