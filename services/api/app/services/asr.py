"""音视频里的语音转写（faster-whisper，进程内推理）。

为什么是 Whisper 系，而且用 faster-whisper 而不是官方 openai-whisper：

1. 官方实现在 CPU 上慢得不能用（30 分钟讲解课要跑一两个小时）。
   faster-whisper 用 CTranslate2 做 int8 量化推理，CPU 上通常快三倍以上，
   而且不需要装 PyTorch —— 那一个包就 2GB 起。
2. 自带 VAD（Silero），能跳过静音。讲解视频里静音常占一半时长，不跳就是白烧 CPU。
3. 解码走 PyAV，mp3 / wav / m4a / flac / ogg / mp4 / mov 直接喂，
   不需要系统里再装 ffmpeg 命令行。和 OCR 那层的取舍一致：装完 Python 依赖就能跑，
   换台机器行为不变。

代价必须写清楚，不能藏：

1. 模型权重首次使用时联网下载（small 约 460MB、medium 约 1.5GB），之后走本地缓存。
   内网部署可以预置模型目录，把 ASR_MODEL 直接指向本地路径。
2. 推理是 CPU 密集操作，多任务会排在同一个锁上串行执行。
3. Whisper 对中文长音频有两个老毛病：**整段重复**和**片尾幻觉**
   （「请不吝点赞 订阅 转发」）。这是模型自身的问题，这里做了过滤，
   但不能保证百分之百干净 —— 所以转写结果的置信度必须如实上报，
   让低置信度的片段进入待确认，而不是混在正常内容里交付出去。

这一层只负责「音频文件 → 带时间戳的句子」。切分、分类、质量检查仍由处理管线完成，
转写不改变任何已有逻辑。
"""

from __future__ import annotations

import importlib.util
import logging
import math
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac", ".aiff", ".aif", ".opus"}

DEFAULT_MODEL = "small"
DEFAULT_LANGUAGE = "zh"
DEFAULT_DEVICE = "cpu"
DEFAULT_COMPUTE_TYPE = "int8"
DEFAULT_BEAM_SIZE = 5
DEFAULT_MIN_CONFIDENCE = 0.35
DEFAULT_MAX_SECONDS = 5400

SENTENCE_END = "。！？；!?;…"
# 合段时一段至少攒到这么长，否则整篇会变成「一句一段」，
# 后续切分会把每个短段各自当成一个知识单元。
PARAGRAPH_MIN_CHARS = 60

# 中文 Whisper 在静音、片头片尾最常见的几类幻觉。这些话在原始录音里根本不存在，
# 写进知识单元就会被 Agent 当成景区或课堂上的原话引用出去 —— 比漏掉更危险。
# 故意不收录「谢谢观看」这类真实结束语，避免把正常内容误删。
HALLUCINATION_PATTERNS = (
    "请不吝点赞",
    "订阅转发",
    "打赏支持",
    "字幕由",
    "字幕志愿者",
    "amara.org",
    "明镜与点点",
    "感谢您收看本期节目",
)

_state_lock = threading.Lock()
_models: dict[tuple[str, str, str], Any] = {}
_model_error: str | None = None
_infer_lock = threading.Lock()


class AsrUnavailableError(Exception):
    """转写组件没装，或模型加载失败。必须让上层如实报告，不能静默跳过。"""


@dataclass(slots=True)
class AsrSegment:
    text: str
    start: float
    end: float
    confidence: float


@dataclass(slots=True)
class Transcript:
    """一段音视频的转写结果。"""

    segments: list[AsrSegment] = field(default_factory=list)
    language: str = ""
    duration: float = 0.0
    dropped: int = 0
    model: str = ""

    @property
    def mean_confidence(self) -> float:
        if not self.segments:
            return 0.0
        return sum(segment.confidence for segment in self.segments) / len(self.segments)


def available() -> bool:
    """只探测能否导入，不真正加载模型（加载要几秒，不该发生在启动路径上）。"""
    for module in ("faster_whisper", "ctranslate2", "av"):
        if importlib.util.find_spec(module) is None:
            return False
    return True


def describe(model: str = DEFAULT_MODEL, language: str = DEFAULT_LANGUAGE) -> dict[str, Any]:
    """给能力接口用的一句话说明。"""
    lang_label = language or "自动识别"
    if not available():
        return {
            "available": False,
            "engine": "faster-whisper",
            "label": "未安装语音转写组件",
            "hint": "安装可选依赖后可转写音频与视频：pip install -e \"services/api[asr]\"",
            "model": model_label(model),
            "language": lang_label,
        }
    if _model_error:
        return {
            "available": False,
            "engine": "faster-whisper",
            "label": "语音转写加载失败",
            "hint": _model_error,
            "model": model_label(model),
            "language": lang_label,
        }
    return {
        "available": True,
        "engine": "faster-whisper",
        "label": f"Whisper {model_label(model)}",
        "hint": f"可转写音频与视频语音（语种 {lang_label}），首次使用需下载模型",
        "model": model_label(model),
        "language": lang_label,
    }


def model_label(model: str) -> str:
    """把模型配置压成能读的名字。

    ASR_MODEL 允许填本地目录（内网部署预置模型），直接原样写进界面会是一串
    /Users/.../snapshots/<sha>。这里还原成 large-v3 这种规格名。
    """
    match = re.search(r"faster-whisper-([\w.\-]+)/snapshots", model)
    if match:
        return match.group(1)
    name = Path(model).name or model
    return name if len(name) <= 32 else "本地模型"


def _build_model(
    model_name: str,
    device: str,
    compute_type: str,
    cache_dir: Path,
) -> Any:
    """懒加载单例，按（模型、设备、精度）分别缓存。加载一次要几秒且吃内存。"""
    global _model_error
    key = (model_name, device, compute_type)
    cached = _models.get(key)
    if cached is not None:
        return cached
    with _state_lock:
        cached = _models.get(key)
        if cached is not None:
            return cached
        if _model_error:
            raise AsrUnavailableError(_model_error)
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            from faster_whisper import WhisperModel  # noqa: PLC0415 - 惰性导入是刻意的

            # download_root 指到数据目录，模型才会跟着部署迁移，而不是落在用户主目录。
            engine = WhisperModel(
                model_name,
                device=device,
                compute_type=compute_type,
                download_root=str(cache_dir),
                num_workers=1,
            )
        except Exception as exc:  # noqa: BLE001
            _model_error = f"语音转写模型加载失败：{exc}"
            logger.warning(_model_error)
            raise AsrUnavailableError(_model_error) from exc
        _models[key] = engine
    return engine


def _confidence(avg_logprob: Any) -> float:
    """把 Whisper 的平均对数概率折算成 0–1 的可信度。

    avg_logprob 通常在 -0.1（很清楚）到 -1.0（几乎听不清）之间，取 exp 后
    正好落在 0.37–0.90，和人耳听感的排序一致。截断到 0–1 防止异常值溢出。
    """
    try:
        value = float(avg_logprob)
    except (TypeError, ValueError):
        return 0.5
    return max(0.0, min(1.0, math.exp(min(0.0, value))))


def _normalize(text: str) -> str:
    return re.sub(r"[\s，。、；：！？,.;:!?…~—\-\"'“”‘’（）()\[\]【】]", "", text).lower()


# 中文里 Whisper 偶尔吐半角标点（"各位游客朋友,欢迎"）。同一句交付给 Agent 时，
# 混用半角全角看着就像被抓取的脏数据，这里统一成全角。
_HALF_TO_FULL = {",": "，", ";": "；", "!": "！", "?": "？", ":": "：", "(": "（", ")": "）"}


def _normalize_punctuation(text: str, chinese: bool) -> str:
    if not chinese:
        return text
    result = "".join(_HALF_TO_FULL.get(char, char) for char in text)
    # 全角标点后面不该再跟空格
    return re.sub(r"(?<=[，。、；：！？）])\s+", "", result)


def _is_hallucination(text: str) -> bool:
    lowered = text.lower()
    return any(pattern in lowered for pattern in HALLUCINATION_PATTERNS)


def _is_loop(text: str, previous: str) -> bool:
    """连续两句一模一样，或同一小句重复三遍以上 —— Whisper 卡带的标准形状。"""
    normalized = _normalize(text)
    if not normalized:
        return True
    if len(normalized) >= 8 and normalized == previous:
        return True
    for size in range(2, max(3, len(normalized) // 3) + 1):
        unit = normalized[:size]
        if len(unit) * 3 > len(normalized):
            break
        if unit * (len(normalized) // size) == normalized[: size * (len(normalized) // size)]:
            if len(normalized) // size >= 3:
                return True
    return False


def _should_drop(text: str, segment: Any, min_confidence: float, previous: str) -> bool:
    if getattr(segment, "no_speech_prob", 0.0) > 0.65:
        return True
    if _confidence(getattr(segment, "avg_logprob", 0.0)) < min_confidence:
        return True
    if _is_hallucination(text):
        return True
    return _is_loop(text, previous)


def decode_audio(
    path: Path,
    *,
    sample_rate: int = 16000,
    max_seconds: int = DEFAULT_MAX_SECONDS,
) -> Any:
    """把任意音频/视频解成 16kHz 单声道 float32 数组。

    为什么不直接用 faster-whisper 自带的 decode_audio：它内部调用
    `av.open(..., metadata_errors="ignore")`，而这个参数在 PyAV 19 已经被删掉，
    两个库各自升级就会直接抛 `TypeError`，用户看到的只是「转写失败」。
    自己解码还多一个好处 —— 可以在解码阶段就截断，不用为了前十分钟
    把两小时的会议录音整个读进内存。
    """
    import av  # noqa: PLC0415 - 与媒体能力一起懒加载
    import numpy as np  # noqa: PLC0415

    limit = int(max_seconds * sample_rate) if max_seconds else None
    chunks: list[Any] = []
    total = 0
    resampler = av.AudioResampler(format="flt", layout="mono", rate=sample_rate)
    try:
        with av.open(str(path)) as container:
            if not container.streams.audio:
                raise AsrUnavailableError("这段文件里没有音轨，无法转写语音")
            stream = container.streams.audio[0]
            stream.thread_type = "AUTO"
            for frame in container.decode(stream):
                for resampled in resampler.resample(frame):
                    chunks.append(np.asarray(resampled.to_ndarray(), dtype=np.float32).reshape(-1))
                    total += chunks[-1].size
                if limit is not None and total >= limit:
                    break
            for resampled in resampler.resample(None):
                chunks.append(np.asarray(resampled.to_ndarray(), dtype=np.float32).reshape(-1))
    except AsrUnavailableError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AsrUnavailableError(f"音频解码失败：{exc}") from exc

    if not chunks:
        return np.zeros(0, dtype=np.float32)
    audio = np.concatenate(chunks)
    return audio[:limit] if limit is not None else audio


def transcribe(
    path: Path,
    *,
    model: str = DEFAULT_MODEL,
    device: str = DEFAULT_DEVICE,
    compute_type: str = DEFAULT_COMPUTE_TYPE,
    language: str = DEFAULT_LANGUAGE,
    beam_size: int = DEFAULT_BEAM_SIZE,
    vad_filter: bool = True,
    cache_dir: Path,
    max_seconds: int = DEFAULT_MAX_SECONDS,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    initial_prompt: str | None = None,
) -> Transcript:
    """转写一个音频或视频文件。视频不需要预先抽音轨：PyAV 会解出音频流。"""
    engine = _build_model(model, device, compute_type, cache_dir)
    audio = decode_audio(path, max_seconds=max_seconds)
    if audio.size == 0:
        return Transcript(segments=[], language=language, duration=0.0, model=model)

    segments: list[AsrSegment] = []
    dropped = 0
    previous = ""
    with _infer_lock:
        items, info = engine.transcribe(
            audio,
            language=language or None,
            beam_size=beam_size,
            vad_filter=vad_filter,
            vad_parameters={"min_silence_duration_ms": 500},
            # 关掉上下文串联。开着它中文长音频会把上一句顺下来，
            # 形成整段重复，这是最常见的一类「看起来很像真的」的脏数据。
            condition_on_previous_text=False,
            # 领域提示词只放专有名词（场馆名、学科、朝代）。中文同音字太多，
            # 「缠枝莲纹」被听成「缠织莲文」这类错误靠模型自己几乎纠不回来。
            initial_prompt=initial_prompt or None,
        )
        for item in items:
            start = float(getattr(item, "start", 0.0) or 0.0)
            if max_seconds and start >= max_seconds:
                logger.warning("音频超过 %d 秒，只转写了前 %d 秒", max_seconds, max_seconds)
                break
            text = (getattr(item, "text", "") or "").strip()
            if not text:
                continue
            if _should_drop(text, item, min_confidence, previous):
                dropped += 1
                continue
            chinese = "zh" in (language or getattr(info, "language", "") or "").lower()
            text = _normalize_punctuation(text, chinese)
            segments.append(
                AsrSegment(
                    text=text,
                    start=start,
                    end=float(getattr(item, "end", start) or start),
                    confidence=_confidence(getattr(item, "avg_logprob", 0.0)),
                )
            )
            previous = _normalize(text)

    transcript = Transcript(
        segments=segments,
        language=str(getattr(info, "language", "") or language or ""),
        duration=float(getattr(info, "duration", 0.0) or 0.0),
        dropped=dropped,
        model=model,
    )
    logger.info(
        "语音转写完成：保留 %d 句，丢弃 %d 句（静音/低置信度/幻觉），平均置信度 %.2f，语种 %s",
        len(segments),
        dropped,
        transcript.mean_confidence,
        transcript.language,
    )
    return transcript


def group_segments(
    segments: list[AsrSegment],
    *,
    max_chars: int = 900,
    max_gap_seconds: float = 2.5,
) -> list[list[AsrSegment]]:
    """按「停顿 + 长度」分组，每组对应一个知识单元的时间段。

    只按长度切会把一句话切成两半；只按停顿切又会因为讲解词几乎没有长停顿，
    一组攒到十几分钟。两个条件同时用，效果最接近人听一段话的分段直觉。
    """
    groups: list[list[AsrSegment]] = []
    current: list[AsrSegment] = []
    length = 0
    for segment in segments:
        gap = segment.start - current[-1].end if current else 0.0
        if current and (length + len(segment.text) > max_chars or gap > max_gap_seconds):
            groups.append(current)
            current = []
            length = 0
        current.append(segment)
        length += len(segment.text)
    if current:
        groups.append(current)
    return groups


def join_segments(segments: list[AsrSegment]) -> str:
    """逐句拼段落：中文句之间不加空格，英文句之间加一个。"""
    text = ""
    for segment in segments:
        piece = segment.text.strip()
        if not piece:
            continue
        if not text:
            text = piece
            continue
        if text[-1].isascii() and text[-1].isalnum() and piece[0].isascii():
            text += " " + piece
        else:
            text += piece
    return text


def paragraphs(segments: list[AsrSegment], *, min_chars: int = PARAGRAPH_MIN_CHARS) -> list[str]:
    """把句子合成段落。

    为什么不能一句一段：切分器看到「独立成段且不带标点的短行」会当成篇名去切，
    转写结果里的短句正好符合这个形状，一句一段会让一个知识单元只有一句话。
    为什么也不能整段一坨：交付给 Agent 的正文需要可引用的自然段。
    """
    result: list[str] = []
    buffer: list[AsrSegment] = []
    for segment in segments:
        buffer.append(segment)
        text = join_segments(buffer)
        if text and text[-1] in SENTENCE_END and len(text) >= min_chars:
            result.append(text)
            buffer = []
    tail = join_segments(buffer)
    if tail:
        result.append(tail)
    return [item for item in result if item]


def timestamp(seconds: float) -> str:
    """把秒数写成 00:12 / 1:02:03，用于给每段标出处在这个音频的哪个位置。"""
    total = max(0, int(round(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def reset() -> None:
    """测试用：清掉已加载的模型，让下次调用重新初始化。"""
    global _model_error
    with _state_lock:
        _models.clear()
        _model_error = None
