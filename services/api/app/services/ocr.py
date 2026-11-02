"""图片与扫描件的文字识别（PaddleOCR，进程内推理）。

为什么是 PaddleOCR，不用本机自带的识别能力：

产品要能在 Linux 服务器、Docker、客户自己的机器上跑出同一套行为。
调用 macOS Vision 或命令行 tesseract，意味着每个部署环境都得另外准备
二进制和语言包，识别结果也很难干净地接回处理管线。PaddleOCR 是纯 Python
依赖，装完即用，中文识别质量在开源方案里属于第一档。

代价必须写清楚，不能藏：

1. 依赖体积大（paddlepaddle + paddlex 数百 MB），所以放进可选依赖 `[ocr]`，
   默认安装不含。没装时系统如实报告「未安装 OCR 组件」，绝不伪造识别结果。
2. 首次运行需要联网下载模型权重，之后走本地缓存。
3. 推理是 CPU 密集操作，多任务会排在同一个锁上串行执行。

这一层只负责「图片字节 → 带置信度的文本行」，切分、分类、质量检查仍由
处理管线完成，OCR 不改变任何已有逻辑。
"""

from __future__ import annotations

import importlib.util
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}

# 句末标点。OCR 按视觉行返回，中文段落常被切成若干短行，
# 这些标点出现的位置才是真正的语义断点。
SENTENCE_END = "。！？；!?;…"

# 段落重建的间距阈值：两行垂直间距超过行高的这个倍数，判为新段落。
PARAGRAPH_GAP_RATIO = 1.8

# 中文序号开头的小节标题。教材、教案、展陈讲解稿几乎都用这种序号。
# 关键点：OCR 出来的标题与正文行距往往一模一样，靠垂直间距分不开，
# 只能靠这个排版信号 —— 不识别的话标题会被粘进正文，整段超过标题长度
# 阈值，后续切分就完全失效，一页内容只出一个知识单元。
SECTION_HEADING_PATTERN = re.compile(
    r"^\s*(?:"
    r"第[一二三四五六七八九十百零〇\d]+[节章篇部讲课]"
    r"|[一二三四五六七八九十]+、"
    r"|[（(][一二三四五六七八九十\d]+[）)]"
    r"|\d+[.、]"
    r")"
)
HEADING_MAX_CHARS = 26

_state_lock = threading.Lock()
_engine: Any = None
_engine_error: str | None = None
_infer_lock = threading.Lock()


class OcrUnavailableError(Exception):
    """OCR 组件没装，或初始化失败。必须让上层如实报告，不能静默跳过。"""


@dataclass(slots=True)
class OcrLine:
    text: str
    confidence: float
    top: float | None = None
    height: float | None = None


@dataclass(slots=True)
class OcrResult:
    """一页或一张图的识别结果。"""

    lines: list[OcrLine] = field(default_factory=list)
    dropped: int = 0

    @property
    def mean_confidence(self) -> float:
        if not self.lines:
            return 0.0
        return sum(line.confidence for line in self.lines) / len(self.lines)

    def paragraphs(self) -> list[str]:
        """把视觉行还原成语义段落。

        直接把每行用换行拼起来会造成两个真实问题：切分器会把独立短行当成
        篇名去切（OCR 出来的行几乎都很短），以及交付给 Agent 的正文全是
        断行。所以按小节标题、句读与行间距重新合段。
        """
        paragraphs: list[str] = []
        buffer: list[str] = []
        previous: OcrLine | None = None

        for line in self.lines:
            text = line.text.strip()
            if not text:
                continue
            # 小节标题必须独立成段：它后面紧跟的正文行距通常与正文相同，
            # 靠间距分不开，一旦粘上就再也切不动了。
            if _looks_like_heading(text):
                if buffer:
                    paragraphs.append(_join(buffer))
                    buffer = []
                paragraphs.append(text)
                previous = line
                continue
            if buffer and _starts_new_paragraph(previous, line):
                paragraphs.append(_join(buffer))
                buffer = []
            buffer.append(text)
            if text[-1] in SENTENCE_END:
                paragraphs.append(_join(buffer))
                buffer = []
            previous = line

        if buffer:
            paragraphs.append(_join(buffer))
        return [item for item in paragraphs if item]


def _looks_like_heading(text: str) -> bool:
    """短、以序号开头、不以句末标点收尾 —— 可以确定是小节标题。"""
    if len(text) > HEADING_MAX_CHARS:
        return False
    if not SECTION_HEADING_PATTERN.match(text):
        return False
    return text[-1] not in SENTENCE_END


def _starts_new_paragraph(previous: OcrLine | None, current: OcrLine) -> bool:
    if previous is None:
        return False
    if previous.top is None or current.top is None:
        return False
    height = current.height or previous.height
    if not height or height <= 0:
        return False
    return (current.top - previous.top) > height * PARAGRAPH_GAP_RATIO


def _join(parts: list[str]) -> str:
    """中文行之间不加空格；英文行之间要加，否则单词会被粘在一起。"""
    text = ""
    for part in parts:
        if not text:
            text = part
            continue
        if text[-1].isascii() and text[-1].isalnum() and part[0].isascii() and part[0].isalnum():
            text += " " + part
        else:
            text += part
    return text


def available() -> bool:
    """只探测能否导入，不真正加载（加载一次要几百毫秒，不该发生在启动路径上）。"""
    if importlib.util.find_spec("paddleocr") is None:
        return False
    try:
        importlib.util.find_spec("paddle")
    except (ImportError, ValueError):
        return False
    return importlib.util.find_spec("paddle") is not None


def describe(lang: str = "ch") -> dict[str, Any]:
    """给能力接口用的一句话说明。"""
    if not available():
        return {
            "available": False,
            "engine": "paddleocr",
            "label": "未安装 OCR 组件",
            "hint": "安装可选依赖后可识别图片与扫描件：pip install -e \"services/api[ocr]\"",
            "lang": lang,
            "location": "local",
        }
    if _engine_error:
        return {
            "available": False,
            "engine": "paddleocr",
            "label": "OCR 组件加载失败",
            "hint": _engine_error,
            "lang": lang,
            "location": "local",
        }
    return {
        "available": True,
        "engine": "paddleocr",
        "label": "PaddleOCR",
        "hint": f"可识别图片与扫描件（语言 {lang}），首次使用需下载模型",
        "lang": lang,
        "location": "local",
    }


def _build_engine(lang: str, cache_dir: Path) -> Any:
    """懒加载单例。模型加载慢且占内存，绝不能每次调用都新建。"""
    global _engine, _engine_error
    if _engine is not None:
        return _engine
    with _state_lock:
        if _engine is not None:
            return _engine
        if _engine_error:
            raise OcrUnavailableError(_engine_error)
        try:
            # 模型缓存放到项目数据目录，避免落到用户主目录后无法随部署迁移。
            cache_dir.mkdir(parents=True, exist_ok=True)
            os.environ.setdefault("PADDLE_PDX_CACHE_HOME", str(cache_dir))
            # PaddleX 启动时会探测 HuggingFace / ModelScope / AIStudio 是否可达，
            # 探测不到就直接拒绝运行。走代理或在内网部署时这个探测经常误报，
            # 于是「装好了却用不了」。真正的下载失败会自己抛错，不需要它替我们把关。
            os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
            from paddleocr import PaddleOCR  # noqa: PLC0415 - 惰性导入是刻意的

            # 关掉文档方向分类与去畸变：导览照片、展陈图录基本是正拍的，
            # 开着只是白白多花时间。
            _engine = PaddleOCR(
                lang=lang,
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=False,
            )
        except Exception as exc:  # noqa: BLE001
            _engine_error = f"OCR 引擎初始化失败：{exc}"
            logger.warning(_engine_error)
            raise OcrUnavailableError(_engine_error) from exc
    return _engine


def _normalize(raw: Any) -> list[OcrLine]:
    """兼容 PaddleOCR 3.x（predict + rec_texts/rec_scores）与 2.x（ocr + 坐标列表）。"""
    lines: list[OcrLine] = []
    if not raw:
        return lines

    for page in raw:
        # 3.x：结果对象可按 key 取值，也可能是带 .json 的包装
        texts = None
        scores = None
        boxes = None
        if isinstance(page, dict):
            texts = page.get("rec_texts")
            scores = page.get("rec_scores")
            boxes = page.get("rec_boxes")
        elif hasattr(page, "__getitem__"):
            try:
                texts = page["rec_texts"]
                scores = page["rec_scores"]
                boxes = page.get("rec_boxes") if hasattr(page, "get") else None
            except (KeyError, TypeError, IndexError):
                texts = None

        if texts is not None:
            for index, text in enumerate(texts):
                score = float(scores[index]) if scores is not None and index < len(scores) else 0.0
                top, height = _box_geometry(boxes[index] if boxes is not None and index < len(boxes) else None)
                lines.append(OcrLine(text=str(text), confidence=score, top=top, height=height))
            continue

        # 2.x：[ [box, (text, score)], ... ]
        for item in page or []:
            try:
                box, payload = item[0], item[1]
                text, score = payload[0], float(payload[1])
            except (TypeError, IndexError, ValueError):
                continue
            top, height = _box_geometry(box)
            lines.append(OcrLine(text=str(text), confidence=score, top=top, height=height))
    return lines


def _box_geometry(box: Any) -> tuple[float | None, float | None]:
    """从矩形或四点多边形里取出上边缘与高度，用于段落重建。

    注意 PaddleOCR 返回的是 numpy 标量，不是 Python float。用
    `isinstance(value, float)` 判断会把它们全部漏掉，结果行位置全是 None，
    段落只能靠句末标点切 —— 标题就会被粘进正文。这里统一先转 float。
    """
    if box is None:
        return None, None
    try:
        points = list(box)
    except TypeError:
        return None, None

    try:
        flat = [float(value) for value in points]
    except (TypeError, ValueError):
        flat = None

    if flat is not None and len(flat) == 4:
        _x1, y1, _x2, y2 = flat
        return y1, max(y2 - y1, 0.0)

    try:
        ys = [float(point[1]) for point in points]
    except (TypeError, ValueError, IndexError):
        return None, None
    if not ys:
        return None, None
    return min(ys), max(ys) - min(ys)


def read_image(path: Path) -> Any:
    """读成 numpy 数组再交给识别。

    PaddleOCR 3.x 只接受 `numpy.ndarray` 或路径字符串。传 PIL 对象不会报错，
    而是被静默忽略，最后表现为「没有识别到文字」—— 这个坑排查起来非常费劲，
    所以这里统一转成 ndarray，顺便也绕开了中文路径在部分平台上的编码问题。
    """
    import numpy as np  # noqa: PLC0415 - 与 OCR 一起懒加载
    from PIL import Image  # noqa: PLC0415

    with Image.open(path) as image:
        return np.array(image.convert("RGB"))


def recognize(image: Any, *, lang: str, cache_dir: Path, min_confidence: float) -> OcrResult:
    """对一张图片（PIL Image 或路径）做识别，返回过滤后的文本行。"""
    engine = _build_engine(lang, cache_dir)
    with _infer_lock:
        if hasattr(engine, "predict"):
            raw = engine.predict(image)
        else:  # 2.x
            raw = engine.ocr(image, cls=False)

    lines = _normalize(raw)
    kept = [line for line in lines if line.confidence >= min_confidence and line.text.strip()]
    result = OcrResult(lines=kept, dropped=len(lines) - len(kept))
    logger.info(
        "OCR 完成：保留 %d 行，丢弃 %d 行低置信度内容，平均置信度 %.2f",
        len(kept),
        result.dropped,
        result.mean_confidence,
    )
    return result


def recognize_pdf_pages(
    path: Path,
    *,
    lang: str,
    cache_dir: Path,
    min_confidence: float,
    dpi: int,
    max_pages: int,
    page_filter: Any = None,
) -> list[tuple[int, OcrResult]]:
    """把 PDF 指定页渲染成图片再识别。扫描件没有文字层，只能走这条路。

    `page_filter(page_index)` 返回 False 时跳过该页 —— 混合型 PDF 里文字页
    已经能直接抽取，重复 OCR 既慢又容易引入错字。
    """
    import numpy as np  # noqa: PLC0415 - 与 OCR 一起懒加载
    import pypdfium2 as pdfium  # noqa: PLC0415

    document = pdfium.PdfDocument(str(path))
    results: list[tuple[int, OcrResult]] = []
    try:
        total = len(document)
        for index in range(min(total, max_pages)):
            if page_filter is not None and not page_filter(index):
                continue
            page = document[index]
            try:
                bitmap = page.render(scale=dpi / 72)
                # 与 read_image 同理：识别只吃 ndarray，PIL 对象会被静默忽略。
                image = np.array(bitmap.to_pil().convert("RGB"))
            finally:
                page.close()
            results.append((index + 1, recognize(image, lang=lang, cache_dir=cache_dir, min_confidence=min_confidence)))
    finally:
        document.close()
    return results


def reset() -> None:
    """测试用：清掉已加载的引擎，让下次调用重新初始化。"""
    global _engine, _engine_error
    with _state_lock:
        _engine = None
        _engine_error = None
