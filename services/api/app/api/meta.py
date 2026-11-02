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
from app.services import asr, compute, egress, ocr, unlimited_ocr, video, vision

router = APIRouter(prefix="/meta", tags=["meta"])


def _ocr_capability(settings) -> dict:
    """报告"这一次到底由谁在识别"。

    四种引擎配置要给出四种不同的答案，不能只报一个 available：
    PaddleOCR 给逐字结果，云端 Unlimited-OCR 给版面重排后的结构化正文，
    两者的能力边界完全不同 —— 前者读不了公式和表格，后者正文不等于原图。
    本地优先模式还要说清「什么时候会升级到云端」，否则用户无法预估费用。
    """
    local = ocr.describe(settings.ocr_lang)
    cloud = unlimited_ocr.describe(settings)
    mode = compute.resolve_ocr_mode(settings)

    if mode == "local":
        info = local
        if settings.local_only:
            info = {**local, "hint": f"{local['hint']}。LOCAL_ONLY=true，云端识别不会发起请求。"}
    elif mode == "cloud":
        info = (
            cloud
            if cloud["available"]
            else {
                **cloud,
                "available": False,
                "label": "云端识别未配置",
                "hint": (
                    "OCR_ENGINE=unlimited，但 BAIDU_OCR_API_KEY / BAIDU_OCR_SECRET_KEY "
                    "没有配置，图片与扫描件暂不可识别。"
                ),
            }
        )
    elif mode == "local_first":
        if local["available"]:
            if cloud["available"]:
                info = {
                    **local,
                    "label": f"本地优先 · {local['label']}",
                    "hint": (
                        "先在本机识别（免费、不出网），字数过少或置信度偏低的页才升级到"
                        "云端重识别 —— 按页计费，只补短板。"
                    ),
                }
            else:
                info = {
                    **local,
                    "label": f"{local['label']}（仅本地）",
                    "hint": f"{local['hint']}。云端未配置，全程不出内网。",
                }
        elif cloud["available"]:
            # 本地组件没装：本地优先此时等于全量走云端，必须直说，别让用户以为在省钱。
            info = {
                **cloud,
                "label": "云端识别（本地组件未安装）",
                "hint": "本地 OCR 组件未安装，OCR_ENGINE=local_first 下全部走云端识别，按页计费。",
            }
        else:
            info = {
                **local,
                "hint": (
                    f"{local['hint']}。云端也未配置，扫描件与图片暂不可识别。"
                ),
            }
    elif cloud["available"]:
        info = cloud
        if local["available"]:
            info = {**cloud, "hint": f"{cloud['hint']}本地 PaddleOCR 作为失败回退。"}
    else:
        info = local
        if not local["available"]:
            info = {
                **local,
                "hint": (
                    f"{local['hint']} 也可以在 BAIDU_OCR_API_KEY / BAIDU_OCR_SECRET_KEY "
                    "配置云端识别，公式与表格还原得更好。"
                ),
            }

    if not settings.ocr_enabled:
        info = {
            **info,
            "available": False,
            "label": "OCR 已关闭",
            "hint": "OCR_ENABLED=false。图片与扫描件会作为待处理资料列出，不会被识别。",
        }
    return info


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
    llm_location = egress.location_of(client.base_url) if ready else "local"
    if ready and settings.local_only and llm_location == "cloud":
        # 只本地模式不能悄悄连公网模型：能力接口先说清楚，处理时会退回规则。
        ready = False
        hint = "LOCAL_ONLY=true，但大模型地址不是本机/内网，处理时会退回规则抽取。"
    elif ready:
        where = "本机/内网模型" if llm_location == "local" else "云端模型"
        hint = f"分类、摘要、主题与关系由{where}判断，正文仍是原文切片。"
    elif settings.llm_enabled:
        hint = "已开启大模型，但缺少接口地址或模型名，处理时会退回规则抽取。"
    else:
        hint = "当前使用规则抽取：切分、分类与检查可靠，但摘要和关系判断不如大模型。"
    ocr_info = _ocr_capability(settings)

    asr_info = asr.describe(settings.asr_model, settings.asr_language)
    if not settings.asr_enabled:
        asr_info = {
            **asr_info,
            "available": False,
            "label": "语音转写已关闭",
            "hint": "ASR_ENABLED=false。音频与视频会作为待处理资料列出，其中的语音不会被整理成文字。",
        }
    video_info = video.describe(settings.video_keyframes_enabled)
    # 画面文字要逐帧读，走的是本地引擎。云端识别可用不代表视频画面能读 ——
    # 一帧一次远程调用，24 帧要等好几分钟，这条路径只支持本地 OCR。
    if video_info["available"] and not ocr.available():
        video_info = {
            **video_info,
            "available": False,
            "label": "视频画面暂不可读",
            "hint": "视频抽帧可运行，但读取画面上的文字需要本地 OCR 组件（云端识别不走视频画面）。",
            "keyframes": False,
        }

    return {
        "extractor": {
            "engine": "llm" if ready else "rules",
            "label": "大模型增强" if ready else "规则抽取",
            "model": client.model if ready else "",
            "enabled": settings.llm_enabled,
            "hint": hint,
            "location": llm_location if ready else "local",
        },
        "ocr": ocr_info,
        "asr": asr_info,
        "video": video_info,
        "vision": _vision_capability(settings),
        "compute": compute.summary(settings),
    }


def _vision_capability(settings) -> dict:
    """视觉模型能不能看懂示意图。

    几何图、受力图、实验装置这类「图里话不多」的资料，OCR 只能捞出零星
    标注；视觉模型给出的是整图的结构化描述。描述是模型生成的，只进待确认
    附注，不直接变成可交付正文。
    """
    client = vision.build_client(settings)
    if client is not None:
        where = "本机/内网" if client.location == "local" else "云端"
        return {
            "available": True,
            "label": f"画面理解 · {client.label}",
            "hint": (
                f"示意图（几何图、受力图、实验装置图）由{where}视觉模型生成画面描述，"
                "作为待确认的附注内容，需要人工核对后才交付。"
            ),
            "location": client.location,
            "model": client.model,
        }
    if settings.vision_enabled:
        base_url = (settings.vision_base_url or settings.llm_base_url).strip()
        if settings.local_only and egress.location_of(base_url) == "cloud":
            return {
                "available": False,
                "label": "画面理解已跳过",
                "hint": (
                    "LOCAL_ONLY=true，但视觉模型地址不是本机/内网，"
                    "本次不会发起任何图片上行请求。"
                ),
                "location": "cloud",
                "model": "",
            }
        return {
            "available": False,
            "label": "画面理解未配置",
            "hint": (
                "VISION_ENABLED=true，但缺少 VISION_BASE_URL / VISION_MODEL"
                "（也没有可回落的 LLM_BASE_URL / LLM_MODEL）。"
            ),
            "location": "unset",
            "model": "",
        }
    return {
        "available": False,
        "label": "画面理解未开启",
        "hint": (
            "配置 VISION_BASE_URL / VISION_MODEL 后（本机 vLLM / Ollama 同样可以），"
            "几何图、受力图、实验装置图这类示意图会获得画面描述附注。"
        ),
        "location": "unset",
        "model": "",
    }
