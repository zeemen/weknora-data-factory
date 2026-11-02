"""加工平面：这次处理里，谁在本机跑、谁在公网跑。

产品的默认形态是「加工在本地、成果才上云」：每个数据团队在自己机器上部署
OCR 与视觉模型，中台只把加工好的正文与属性交给 WeKnora。云端能力照样保留——
公式与表格还原得更好，代价是按页计费、数据出内网。两种用法都要能说清楚，
不能靠客户读代码猜。

这个模块把散落在各处的配置收成一个回答：**现在到底谁在干活、有没有请求
会离开内网**。它只读配置、不发请求，能力接口毫秒级返回。
"""

from __future__ import annotations

from typing import Any

from app.config import Settings
from app.services import egress, ocr, unlimited_ocr

# 交付时上行到知识库的东西。写死在代码里而不是让用户配：
# 「原件出不出内网」是产品承诺，不该成为一个可以随手改掉的开关。
OUTBOUND_FIELDS = "知识标题、正文、属性元数据、来源定位"
STAYS_LOCAL = "原件、图片与音视频文件、识别缓存"


def resolve_ocr_mode(settings: Settings | None) -> str:
    """把 OCR_ENGINE 归一成四种行为：local / cloud / auto / local_first。

    LOCAL_ONLY 直接把模式压成 local —— 这条开关的意义就是不给「悄悄走云端」
    留任何后门，不必再让每个调用点各自判断一次。
    """
    if settings is None:
        return "local_first"
    if settings.local_only:
        return "local"
    raw = (settings.ocr_engine or "local_first").strip().lower()
    if raw in {"paddle", "local"}:
        return "local"
    if raw in {"unlimited", "cloud"}:
        return "cloud"
    if raw == "local_first":
        return "local_first"
    return "auto"


def _ocr_item(settings: Settings) -> dict[str, Any]:
    mode = resolve_ocr_mode(settings)
    local = ocr.describe(settings.ocr_lang)
    cloud_ready = unlimited_ocr.available(settings)

    if mode == "cloud":
        return {
            "key": "ocr",
            "label": "图片识别",
            "location": "cloud" if cloud_ready else "off",
            "detail": (
                "云端 Unlimited-OCR 还原公式与表格，按页计费"
                if cloud_ready
                else "OCR_ENGINE=unlimited 但云端凭据未配置"
            ),
        }
    if mode == "auto" and cloud_ready:
        return {
            "key": "ocr",
            "label": "图片识别",
            "location": "cloud",
            "detail": "云端优先，本地 PaddleOCR 兜底（数据出内网、按页计费）",
        }
    if mode == "local_first" and local["available"]:
        return {
            "key": "ocr",
            "label": "图片识别",
            "location": "local",
            "detail": (
                "本地 PaddleOCR 先跑，识别不足的页才升级云端（按页计费）"
                if cloud_ready
                else "本地 PaddleOCR，云端未配置，全程不出内网"
            ),
        }
    if local["available"]:
        return {
            "key": "ocr",
            "label": "图片识别",
            "location": "local",
            "detail": "本地 PaddleOCR，全程不出内网",
        }
    return {
        "key": "ocr",
        "label": "图片识别",
        "location": "off",
        "detail": "未安装本地 OCR 组件，云端也未配置",
    }


def _vision_item(settings: Settings) -> dict[str, Any]:
    base_url = (settings.vision_base_url or settings.llm_base_url).strip()
    model = (settings.vision_model or settings.llm_model).strip()
    if not settings.vision_enabled or not (base_url and model):
        return {
            "key": "vision",
            "label": "画面理解",
            "location": "off",
            "detail": "未配置视觉模型，示意图不做画面描述",
        }
    location = egress.location_of(base_url)
    if settings.local_only and location == "cloud":
        return {
            "key": "vision",
            "label": "画面理解",
            "location": "off",
            "detail": "LOCAL_ONLY=true，视觉模型地址不是本机/内网，已跳过",
        }
    return {
        "key": "vision",
        "label": "画面理解",
        "location": location,
        "detail": (
            f"{model} · 本机/内网推理"
            if location == "local"
            else f"{model} · 云端调用（图片会上行）"
        ),
    }


def _llm_item(settings: Settings) -> dict[str, Any]:
    base_url = settings.llm_base_url.strip()
    if not settings.llm_enabled or not (base_url and settings.llm_model.strip()):
        return {
            "key": "extractor",
            "label": "分类与摘要",
            "location": "local",
            "detail": "规则抽取（不调用任何模型）",
        }
    location = egress.location_of(base_url)
    if settings.local_only and location == "cloud":
        return {
            "key": "extractor",
            "label": "分类与摘要",
            "location": "local",
            "detail": "LOCAL_ONLY=true，大模型地址不是本机/内网，已退回规则抽取",
        }
    return {
        "key": "extractor",
        "label": "分类与摘要",
        "location": location,
        "detail": (
            f"{settings.llm_model} · 本机/内网推理"
            if location == "local"
            else f"{settings.llm_model} · 云端调用（正文片段会上行）"
        ),
    }


def summary(settings: Settings) -> dict[str, Any]:
    """给能力接口用的加工平面说明。四项各说一句「在哪跑」，再补一句出网边界。"""
    items = [_ocr_item(settings), _vision_item(settings), _llm_item(settings)]
    outsourced = [item["label"] for item in items if item["location"] == "cloud"]

    if settings.local_only:
        label = "仅本地加工"
        hint = "LOCAL_ONLY=true：所有模型调用都要求本机或内网地址，云端识别不会发起请求。"
    elif not outsourced:
        label = "本地加工"
        hint = "已启用的能力都在本机运行，只有交付成果上云。"
    else:
        label = "混合加工"
        hint = f"{'、'.join(outsourced)}走云端调用；其余在本机运行。原件始终不出内网。"

    return {
        "local_only": settings.local_only,
        "label": label,
        "hint": hint,
        "items": items,
        "outbound": f"交付时只上行：{OUTBOUND_FIELDS}",
        "stays_local": f"{STAYS_LOCAL}都留在本机",
    }
