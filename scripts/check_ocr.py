#!/usr/bin/env python
"""真实 OCR 自检：跑一次真正的 PaddleOCR 识别，确认引擎能用。

单元测试里 OCR 是 mock 的（加载模型太慢、还要联网下载权重），
所以「接线对不对」和「引擎能不能出字」必须分开验证。这个脚本负责后者。

    .venv/bin/python scripts/check_ocr.py                    # 生成样图并识别
    .venv/bin/python scripts/check_ocr.py 某张展陈照片.jpg
    .venv/bin/python scripts/check_ocr.py 某本扫描教材.pdf
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services" / "api"))

from app.config import Settings
from app.services import ocr
from app.services.extraction import extract_sections

SAMPLE_TEXT = [
    "第三节 勾股定理",
    "直角三角形两条直角边的平方和",
    "等于斜边的平方。",
    "这就是勾股定理，也叫毕达哥拉斯定理。",
]
# 每行之后留多少像素。刻意做成真实排版的样子：标题与正文之间空得开，
# 正文内部按 1.5 倍行距，用来检验「标题独立成段、正文内的断行合并」。
SAMPLE_GAPS = [130, 62, 62, 0]


def find_cjk_font() -> str | None:
    """找一个能画中文的字体，只为生成样图，不影响识别本身。"""
    candidates = [
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Supplemental/Songti.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "C:/Windows/Fonts/msyh.ttc",
    ]
    return next((path for path in candidates if Path(path).exists()), None)


def make_sample(path: Path) -> Path:
    from PIL import Image, ImageDraw, ImageFont

    width, height = 1000, 520
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    font_path = find_cjk_font()
    font = ImageFont.truetype(font_path, 42) if font_path else ImageFont.load_default()

    y = 60
    for line, gap in zip(SAMPLE_TEXT, SAMPLE_GAPS, strict=True):
        draw.text((70, y), line, fill="black", font=font)
        y += gap
    image.save(path)
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="用真实 PaddleOCR 识别一份资料")
    parser.add_argument("path", nargs="?", help="图片或 PDF 路径；省略时自动生成样图")
    parser.add_argument("--lang", default="ch", help="识别语言，默认 ch")
    args = parser.parse_args()

    info = ocr.describe(args.lang)
    print(f"引擎状态：{info['label']}")
    if not info["available"]:
        print(f"  {info['hint']}")
        return 1

    settings = Settings(ocr_lang=args.lang, data_dir=ROOT / "data")
    target = Path(args.path) if args.path else make_sample(Path("/tmp/ocr-sample.png"))
    print(f"待识别：{target}")

    started = time.monotonic()
    try:
        sections = extract_sections(target, settings)
    except Exception as exc:  # noqa: BLE001
        print(f"识别失败：{exc}")
        return 1
    elapsed = time.monotonic() - started

    if not sections:
        print("没有识别到文字。")
        return 1

    print(f"耗时 {elapsed:.2f}s，得到 {len(sections)} 段\n")
    for index, section in enumerate(sections, start=1):
        flag = "（图片识别）" if section.ocr else "（文字层）"
        print(f"[{index}] {section.locator} {flag} 置信度 {section.confidence}")
        print(section.text)
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
