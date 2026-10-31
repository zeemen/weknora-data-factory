"""视频探测与关键帧抽取（PyAV，不需要系统里装 ffmpeg 命令行）。

为什么自己抽帧，不把整段视频丢给多模态模型：

1. 讲解类视频里真正有知识的是**PPT 页、展板、字幕**这些文字画面，
   抽出来送 OCR 就能得到可逐句回溯的原文；让多模态模型看图说话，
   得到的是模型对画面的复述，不是原文，不能作为交付内容。
2. 逐秒全帧送模型或 OCR 既慢又贵。画面变化才是「新信息出现」的信号，
   按场景变化选帧，30 分钟视频通常只剩十几帧。

做法与已知局限：

- 按固定间隔 seek 到目标时间取一帧，比较相邻帧的缩略灰度差，
  超过阈值就记为一个关键帧；两个关键帧之间至少隔一段最短间隔，
  避免同一页材料翻页动画连出七八张。
- **画面静止但字幕在变**的视频（讲课幻灯片不变、字幕滚动）几乎检测不到变化，
  所以保底会再均匀补几帧。这是有意的取舍：宁可多识别几帧，也不要漏掉内容。
- 只取画面，不做版面还原。表格、双栏排版、竖排文字仍是 OCR 的已知短板。
"""

from __future__ import annotations

import importlib.util
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}

# 送 OCR 前把画面缩到这个宽度。4K 原帧识别一张要十几秒，而教材/展板正文
# 在 1600 宽下已经足够清楚，再大只是让队列变慢。
KEYFRAME_MAX_WIDTH = 1600
# 帧签名用的缩略尺寸。比较画面变化只关心整体结构，64×36 足够。
SIGNATURE_SIZE = (64, 36)


class MediaUnavailableError(Exception):
    """PyAV 没装，或文件无法解码。要让上层如实报告，不能假装处理完了。"""


@dataclass(slots=True)
class MediaInfo:
    duration: float
    has_video: bool
    has_audio: bool
    width: int = 0
    height: int = 0


@dataclass(slots=True)
class Keyframe:
    seconds: float
    # 已经是 RGB 的 numpy 数组：OCR 只认 ndarray，传 PIL 对象会被静默忽略。
    image: Any


def available() -> bool:
    """探测 PyAV 与 Pillow。不真正打开文件，启动路径上调用是安全的。"""
    for module in ("av", "PIL"):
        if importlib.util.find_spec(module) is None:
            return False
    return True


def describe(enabled: bool = True) -> dict[str, Any]:
    """给能力接口用的一句话说明。"""
    if not enabled:
        return {
            "available": False,
            "engine": "pyav",
            "label": "视频抽帧已关闭",
            "hint": "ASR_VIDEO_KEYFRAMES=false。视频只会转写语音，不读取画面上的文字。",
            "keyframes": False,
        }
    if not available():
        return {
            "available": False,
            "engine": "pyav",
            "label": "未安装视频解析组件",
            "hint": "安装可选依赖后可读取视频画面：pip install -e \"services/api[asr]\"",
            "keyframes": False,
        }
    return {
        "available": True,
        "engine": "pyav",
        "label": "视频关键帧",
        "hint": "按画面变化抽取关键帧并识别画面文字，不需要安装 ffmpeg",
        "keyframes": True,
    }


def probe(path: Path) -> MediaInfo:
    """读出时长与音视频流。视频里有没有音轨，决定了要不要去转写。"""
    if not available():
        raise MediaUnavailableError(
            "视频解析需要 PyAV 组件，当前环境未安装：pip install -e \"services/api[asr]\""
        )
    import av  # noqa: PLC0415 - 与媒体能力一起懒加载

    try:
        with av.open(str(path)) as container:
            duration = _container_duration(container)
            video = container.streams.video[0] if container.streams.video else None
            audio = container.streams.audio[0] if container.streams.audio else None
            if duration <= 0 and video is not None:
                duration = _stream_duration(video)
            if duration <= 0 and audio is not None:
                duration = _stream_duration(audio)
            return MediaInfo(
                duration=duration,
                has_video=video is not None,
                has_audio=audio is not None,
                width=int(video.codec_context.width) if video is not None else 0,
                height=int(video.codec_context.height) if video is not None else 0,
            )
    except Exception as exc:  # noqa: BLE001
        raise MediaUnavailableError(f"无法读取音视频文件：{exc}") from exc


def _container_duration(container: Any) -> float:
    """容器时长以 AV_TIME_BASE 为单位。没有时返回 0，由调用方退回流时长。"""
    import av  # noqa: PLC0415

    if not container.duration:
        return 0.0
    return float(container.duration) / float(av.time_base)


def _stream_duration(stream: Any) -> float:
    if not stream.duration or not stream.time_base:
        return 0.0
    return float(stream.duration * stream.time_base)


def keyframes(
    path: Path,
    *,
    max_frames: int = 24,
    threshold: float = 0.12,
    min_gap_seconds: float = 2.0,
    sample_seconds: float = 1.0,
    max_seconds: int = 1800,
) -> list[Keyframe]:
    """按画面变化挑关键帧。返回的每帧都带时间点，可以写进来源位置。"""
    if not available():
        raise MediaUnavailableError(
            "视频解析需要 PyAV 组件，当前环境未安装：pip install -e \"services/api[asr]\""
        )
    import av  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    frames: list[Keyframe] = []
    limit = 0.0
    try:
        with av.open(str(path)) as container:
            if not container.streams.video:
                return frames
            stream = container.streams.video[0]
            stream.thread_type = "AUTO"
            duration = _container_duration(container) or _stream_duration(stream)
            limit = min(duration, max_seconds) if duration > 0 else float(max_seconds)

            previous = None
            last_sampled = -1.0
            last_kept = -10_000.0
            moment = 0.0
            while moment < limit:
                frame = _frame_at(container, stream, moment)
                moment += sample_seconds
                if frame is None:
                    continue
                actual = _frame_time(frame, moment)
                # 同一秒内 seek 到同一个关键帧是常态：重复帧不比、不存。
                if abs(actual - last_sampled) < 0.001:
                    continue
                last_sampled = actual
                image = _to_image(frame)
                signature = _signature(image, np)
                change = 1.0 if previous is None else float(
                    np.abs(signature - previous).mean() / 255.0
                )
                previous = signature
                if change < threshold or (actual - last_kept) < min_gap_seconds:
                    continue
                frames.append(Keyframe(seconds=actual, image=_to_array(image, np)))
                last_kept = actual
                if len(frames) >= max_frames:
                    break

            # 静止画面（幻灯片不动、只有字幕在变）检测不到变化，均匀补几帧兜底。
            if len(frames) < 2 and limit > 1:
                for extra in _evenly_spaced(container, stream, limit, 3, np):
                    if all(abs(extra.seconds - item.seconds) > 0.5 for item in frames):
                        frames.append(extra)
    except MediaUnavailableError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise MediaUnavailableError(f"视频抽帧失败：{exc}") from exc

    logger.info("视频抽帧完成：%d 帧，时长 %.1f 秒", len(frames), limit)
    return frames[:max_frames]


def _frame_at(container: Any, stream: Any, seconds: float) -> Any:
    """seek 到指定秒并取下一帧。失败返回 None，不中断整段抽帧。"""
    try:
        if stream.time_base:
            offset = int(seconds / float(stream.time_base))
        else:
            offset = int(seconds * 1_000_000)
        container.seek(offset, backward=True, any_frame=False, stream=stream)
        for frame in container.decode(video=stream.index):
            return frame
    except Exception as exc:  # noqa: BLE001
        logger.debug("在 %.1f 秒处取帧失败：%s", seconds, exc)
    return None


def _frame_time(frame: Any, fallback: float) -> float:
    value = getattr(frame, "time", None)
    try:
        return float(value) if value is not None else fallback
    except (TypeError, ValueError):
        return fallback


def _to_image(frame: Any) -> Any:
    """转成 RGB 的 PIL 图像。画面过宽时缩到 OCR 友好的尺寸。"""
    image = frame.to_image().convert("RGB")
    if image.width > KEYFRAME_MAX_WIDTH:
        height = round(image.height * KEYFRAME_MAX_WIDTH / image.width)
        image = image.resize((KEYFRAME_MAX_WIDTH, height))
    return image


def _to_array(image: Any, np: Any) -> Any:
    return np.asarray(image, dtype=np.uint8)


def _signature(image: Any, np: Any) -> Any:
    small = image.convert("L").resize(SIGNATURE_SIZE)
    return np.asarray(small, dtype=np.float32)


def _evenly_spaced(container: Any, stream: Any, limit: float, count: int, np: Any) -> list[Keyframe]:
    frames: list[Keyframe] = []
    for index in range(1, count + 1):
        moment = limit * index / (count + 1)
        frame = _frame_at(container, stream, moment)
        if frame is None:
            continue
        frames.append(Keyframe(seconds=_frame_time(frame, moment), image=_to_array(_to_image(frame), np)))
    return frames
