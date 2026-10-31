#!/usr/bin/env python
"""真实 ASR 与视频关键帧自检：跑一次真正的 Whisper 转写与抽帧识别。

单元测试里模型与抽帧都是 mock 的（加载模型要下载权重、跑一次要几十秒），
所以「接线对不对」和「引擎能不能出字」必须分开验证。这个脚本负责后者：

    .venv/bin/python scripts/check_asr.py                 # 合成语音 + 合成视频，全链路自检
    .venv/bin/python scripts/check_asr.py 讲课录音.m4a
    .venv/bin/python scripts/check_asr.py 导览视频.mp4 --model medium

合成素材用的是 macOS 自带的 `say` 与 PyAV 编码：不联网、不需要 ffmpeg 命令行，
在客户机器上也能重复跑出同一套结论。
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services" / "api"))

from app.config import Settings
from app.services import asr, video
from app.services.extraction import extract_sections

SPEECH = (
    "各位游客朋友，欢迎来到明代瓷器展厅。您眼前这件青花缠枝莲纹瓶，"
    "是明代景德镇窑烧造的。瓶身以缠枝莲为主题纹饰，枝叶连绵不断，寓意生生不息。"
    "参观时请勿使用闪光灯。"
)

# 三段幻灯片：每换一次画面就应当被抽帧抽到，文字应当被 OCR 读出来。
SLIDES = [
    ("明代瓷器展厅", "青花缠枝莲纹瓶 · 明 · 景德镇窑"),
    ("缠枝莲纹", "以莲花为中心，枝叶连绵不断，寓意生生不息。"),
    ("参观提示", "展厅内请勿使用闪光灯，每日 9:00 开馆。"),
]
VIDEO_SIZE = (1280, 720)


def find_cjk_font() -> str | None:
    """找一个能画中文的字体，只为生成样片，不影响识别本身。"""
    candidates = [
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Supplemental/Songti.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "C:/Windows/Fonts/msyh.ttc",
    ]
    return next((path for path in candidates if Path(path).exists()), None)


def synthesize_speech(path: Path) -> bool:
    """用系统 TTS 造一段中文讲解。没有 TTS 就跳过合成素材，交由用户提供文件。"""
    if not shutil.which("say"):
        return False
    voice = "Tingting"
    result = subprocess.run(
        ["say", "-v", voice, "-o", str(path), SPEECH],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        # 没装中文语音就退回默认音色，音质差一些但链路照样能验。
        result = subprocess.run(
            ["say", "-o", str(path), SPEECH], capture_output=True, check=False
        )
    return result.returncode == 0 and path.exists()


def _render_slide(title: str, body: str):
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", VIDEO_SIZE, "white")
    draw = ImageDraw.Draw(image)
    font_path = find_cjk_font()
    title_font = ImageFont.truetype(font_path, 68) if font_path else ImageFont.load_default()
    body_font = ImageFont.truetype(font_path, 40) if font_path else ImageFont.load_default()
    draw.text((90, 110), title, fill="#1b1b1b", font=title_font)
    draw.line([(90, 220), (VIDEO_SIZE[0] - 90, 220)], fill="#206b57", width=3)
    draw.text((90, 270), body, fill="#333333", font=body_font)
    draw.text((90, VIDEO_SIZE[1] - 90), "知识加工台 · 自检样片", fill="#9a9a9a", font=body_font)
    return image


def _read_audio(path: Path) -> list:
    """把音频解成 44.1kHz 立体声，供重新封装进 mp4。"""
    import av

    frames = []
    with av.open(str(path)) as source:
        stream = source.streams.audio[0]
        resampler = av.AudioResampler(format="fltp", layout="stereo", rate=44100)
        for frame in source.decode(stream):
            frames.extend(resampler.resample(frame))
        frames.extend(resampler.resample(None))
    return frames


def build_demo_video(path: Path, audio_path: Path, fps: int = 25) -> float:
    """用 PyAV 合成一段带音轨的讲解视频：三段画面平分配音时长。"""
    from fractions import Fraction

    import av

    audio_frames = _read_audio(audio_path)
    duration = sum(frame.samples for frame in audio_frames) / 44100
    images = [_render_slide(title, body) for title, body in SLIDES]
    frames_per_slide = max(1, round(duration * fps / len(images)))

    with av.open(str(path), "w") as container:
        try:
            vstream = container.add_stream("h264", rate=fps)
        except Exception:  # noqa: BLE001 - 没有 libx264 时退回 mpeg4
            vstream = container.add_stream("mpeg4", rate=fps)
        vstream.width, vstream.height = VIDEO_SIZE
        vstream.pix_fmt = "yuv420p"
        astream = container.add_stream("aac", rate=44100, layout="stereo")

        for frame in audio_frames:
            for packet in astream.encode(frame):
                container.mux(packet)
        for packet in astream.encode(None):
            container.mux(packet)

        total = frames_per_slide * len(images)
        for index in range(total):
            image = images[min(index // frames_per_slide, len(images) - 1)]
            frame = av.VideoFrame.from_image(image)
            frame.pts = index
            frame.time_base = Fraction(1, fps)
            for packet in vstream.encode(frame):
                container.mux(packet)
        for packet in vstream.encode(None):
            container.mux(packet)
    return duration


def report(sections, label: str) -> int:
    if not sections:
        print(f"{label}：没有取到任何文字。")
        return 1
    print(f"{label}：{len(sections)} 段")
    for index, section in enumerate(sections, start=1):
        origin = "语音转写" if section.asr else ("图片识别" if section.ocr else "文字层")
        print(f"  [{index}] {section.locator} · {origin} · 置信度 {section.confidence}")
        print(f"      {section.text.splitlines()[0][:60]}")
    print()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="用真实 Whisper 转写音频/视频")
    parser.add_argument("path", nargs="?", help="音频或视频路径；省略时自动合成样片")
    parser.add_argument("--model", default=None, help="Whisper 模型规格，默认读配置")
    parser.add_argument("--language", default=None, help="语种，默认读配置")
    parser.add_argument(
        "--prompt",
        default=None,
        help="领域提示词（场馆名、展品名等专有名词），能显著减少同音字错误",
    )
    parser.add_argument("--keep", action="store_true", help="保留合成的样片，便于人工听看")
    args = parser.parse_args()

    info = asr.describe(args.model or asr.DEFAULT_MODEL, args.language or asr.DEFAULT_LANGUAGE)
    print(f"转写引擎：{info['label']}")
    if not info["available"]:
        print(f"  {info['hint']}")
        return 1
    video_info = video.describe()
    print(f"视频能力：{video_info['label']}（可抽帧：{video_info['keyframes']}）")

    settings = Settings(data_dir=ROOT / "data")
    if args.model:
        settings.asr_model = args.model

    if args.path:
        target = Path(args.path)
        if not target.exists():
            print(f"文件不存在：{target}")
            return 1
        targets = [target]
        prompt = args.prompt
    else:
        audio = Path("/tmp/asr-sample.aiff")
        if not synthesize_speech(audio):
            print("系统没有可用的中文语音合成（say），请传入一个音频或视频文件。")
            return 1
        clip = Path("/tmp/asr-sample.mp4")
        duration = build_demo_video(clip, audio)
        print(f"已合成样片：{clip}（{duration:.1f} 秒，{len(SLIDES)} 段画面）\n")
        targets = [audio, clip]
        # 合成素材用固定提示词，顺便验证「专有名词能纠正同音字」这条链路：
        # 不带提示词时「缠枝莲纹」会被听成「缠织莲文」。
        prompt = args.prompt or "青花缠枝莲纹瓶，明代景德镇窑，明代瓷器展厅，苏州博物馆"

    if prompt:
        print(f"领域提示词：{prompt}\n")

    failed = 0
    for target in targets:
        print(f"== {target.name} ==")
        if target.suffix.lower() in video.VIDEO_EXTENSIONS:
            media = video.probe(target)
            print(
                f"时长 {media.duration:.1f}s，画面 {media.width}×{media.height}，"
                f"音轨 {'有' if media.has_audio else '无'}"
            )
            frames = video.keyframes(
                target,
                max_frames=settings.video_keyframe_max,
                threshold=settings.video_keyframe_threshold,
                min_gap_seconds=settings.video_keyframe_min_gap_seconds,
                sample_seconds=settings.video_sample_seconds,
                max_seconds=settings.video_max_seconds,
            )
            print(f"抽帧 {len(frames)} 张：" + "、".join(asr.timestamp(f.seconds) for f in frames))

        started = time.monotonic()
        try:
            sections = extract_sections(target, settings, hint=prompt)
        except Exception as exc:  # noqa: BLE001
            print(f"处理失败：{exc}\n")
            failed += 1
            continue
        elapsed = time.monotonic() - started
        print(f"耗时 {elapsed:.1f}s")
        failed += report(sections, "处理结果")

        if target.suffix.lower() in video.VIDEO_EXTENSIONS:
            kinds = {("asr" if s.asr else "ocr" if s.ocr else "text") for s in sections}
            if not {"asr", "ocr"} <= kinds:
                print(f"警告：视频应当同时得到语音与画面两路内容，实际只有 {kinds}\n")
                failed += 1

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
