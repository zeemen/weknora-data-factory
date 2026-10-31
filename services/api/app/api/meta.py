from fastapi import APIRouter, Request

from app.catalog import (
    ATTRIBUTE_FIELDS,
    ENTERPRISES,
    INDUSTRIES,
    KNOWLEDGE_SCOPES,
    PURPOSES,
)
from app.integrations.llm import LLMClient
from app.schemas import CapabilitiesResponse
from app.services import asr, ocr, video

router = APIRouter(prefix="/meta", tags=["meta"])


@router.get("/options")
def get_options() -> dict:
    return {
        "scopes": KNOWLEDGE_SCOPES,
        "industries": INDUSTRIES,
        "enterprises": ENTERPRISES,
        "purposes": PURPOSES,
        "attribute_fields": ATTRIBUTE_FIELDS,
    }


@router.get("/capabilities", response_model=CapabilitiesResponse)
def get_capabilities(request: Request) -> dict:
    """前端据此说明“这次是谁在加工数据”，不暴露任何密钥。"""
    settings = request.app.state.settings
    client = LLMClient(settings)
    ready = settings.llm_enabled and client.available
    if ready:
        hint = "分类、摘要、主题与关系由大模型判断，正文仍是原文切片。"
    elif settings.llm_enabled:
        hint = "已开启大模型，但缺少接口地址或模型名，处理时会退回规则抽取。"
    else:
        hint = "当前使用规则抽取：切分、分类与检查可靠，但摘要和关系判断不如大模型。"
    ocr_info = ocr.describe(settings.ocr_lang)
    if not settings.ocr_enabled:
        ocr_info = {
            **ocr_info,
            "available": False,
            "label": "OCR 已关闭",
            "hint": "OCR_ENABLED=false。图片与扫描件会作为待处理资料列出，不会被识别。",
        }

    asr_info = asr.describe(settings.asr_model, settings.asr_language)
    if not settings.asr_enabled:
        asr_info = {
            **asr_info,
            "available": False,
            "label": "语音转写已关闭",
            "hint": "ASR_ENABLED=false。音频与视频会作为待处理资料列出，其中的语音不会被整理成文字。",
        }
    video_info = video.describe(settings.video_keyframes_enabled)
    # 画面文字要靠 OCR 读出来，OCR 没装时不要说视频画面能处理。
    if video_info["available"] and not ocr_info["available"]:
        video_info = {
            **video_info,
            "available": False,
            "label": "视频画面暂不可读",
            "hint": "视频抽帧可运行，但读取画面上的文字需要 OCR 组件。",
            "keyframes": False,
        }

    return {
        "extractor": {
            "engine": "llm" if ready else "rules",
            "label": "大模型增强" if ready else "规则抽取",
            "model": client.model if ready else "",
            "enabled": settings.llm_enabled,
            "hint": hint,
        },
        "ocr": ocr_info,
        "asr": asr_info,
        "video": video_info,
    }
