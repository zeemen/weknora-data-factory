#!/usr/bin/env python
"""云端 Unlimited-OCR 自检：真实调一次百度接口，确认凭据与链路都通。

单元测试里这三个接口都是假的（不能真烧额度），所以「接线对不对」和
「云端到底能不能出结果」必须分开验证。这个脚本负责后者。

    make check-unlimited-ocr                        # 生成一张样图并解析
    .venv/bin/python scripts/check_unlimited_ocr.py 某页教材翻拍.jpg
    .venv/bin/python scripts/check_unlimited_ocr.py 某本扫描教材.pdf

凭据从环境变量或 .env 读取：BAIDU_OCR_API_KEY / BAIDU_OCR_SECRET_KEY。
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services" / "api"))

from app.config import Settings
from app.services import unlimited_ocr

# 样图刻意做成「标题 + 一段跨行的正文 + 一张三列表格」：
# 这正是本地逐行引擎最容易读坏，而云端引擎应当读对的三件事。
SAMPLE_TITLE = "第五节 二次函数"
SAMPLE_BODY = ["二次函数的一般形式是 y 等于 a 乘 x 的平方", "加 b 乘 x 加 c，其中 a 不等于零。"]
SAMPLE_TABLE = [
    ("x", "1", "2"),
    ("y", "3", "8"),
    ("备注", "过原点", "开口向上"),
]


def find_cjk_font() -> str | None:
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

    width, height = 1100, 760
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    font_path = find_cjk_font()
    title_font = ImageFont.truetype(font_path, 46) if font_path else ImageFont.load_default()
    body_font = ImageFont.truetype(font_path, 32) if font_path else ImageFont.load_default()

    draw.text((70, 56), SAMPLE_TITLE, fill="black", font=title_font)
    y = 150
    for line in SAMPLE_BODY:
        draw.text((70, y), line, fill="black", font=body_font)
        y += 46

    # 画成规整的表格：有表头、有分隔线，检验云端能不能还原成 Markdown 表格。
    top = y + 40
    columns = [90, 360, 620]
    row_height = 54
    for row_index, row in enumerate(SAMPLE_TABLE):
        for column_index, cell in enumerate(row):
            draw.text(
                (columns[column_index], top + row_index * row_height),
                cell,
                fill="black",
                font=body_font,
            )
    for row_index in range(len(SAMPLE_TABLE) + 1):
        line_y = top + row_index * row_height - 10
        draw.line([(80, line_y), (880, line_y)], fill="black", width=2)

    image.save(path)
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="用百度 Unlimited-OCR 解析一份资料")
    parser.add_argument("path", nargs="?", help="图片或 PDF 路径；省略时自动生成样图")
    parser.add_argument("--no-cache", action="store_true", help="忽略本地结果缓存，强制重新解析")
    args = parser.parse_args()

    settings = Settings(data_dir=ROOT / "data")
    if args.no_cache:
        settings.baidu_ocr_cache = False

    info = unlimited_ocr.describe(settings)
    print(f"引擎状态：{info['label']}")
    if not info["available"]:
        print(f"  {info['hint']}")
        print("  在 .env 里填 BAIDU_OCR_API_KEY / BAIDU_OCR_SECRET_KEY 后重跑。")
        return 1

    target = Path(args.path) if args.path else make_sample(Path("/tmp/unlimited-ocr-sample.png"))
    print(f"待解析：{target}")

    started = time.monotonic()
    try:
        document = unlimited_ocr.parse_file(
            target,
            settings,
            cache_dir=settings.data_dir / "ocr-cache",
        )
    except unlimited_ocr.UnlimitedOcrError as exc:
        print(f"解析失败：{exc}")
        return 1
    elapsed = time.monotonic() - started

    print(
        f"耗时 {elapsed:.1f}s，{document.page_count} 页"
        f"{'（命中缓存，未计费）' if document.cached else ''}\n"
    )

    if document.whole_markdown:
        print("—— 整篇 Markdown（没有分页结构）——")
        print(document.whole_markdown)
        return 0

    for page in document.pages:
        print(f"—— 第 {page.page_num} 页 ——")
        print(page.markdown())
        print()

    merged = document.merged_blocks
    tables = sum(1 for page in document.pages for block in page.blocks if block.kind == "table")
    titles = sum(1 for page in document.pages for block in page.blocks if block.kind == "title")
    print(f"统计：标题 {titles} 个，表格 {tables} 张，跨页合并段落 {merged} 处")
    if tables == 0:
        print("提示：这张样图里有表格，但结果里没有 table 块，说明服务端没识别出版式。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
