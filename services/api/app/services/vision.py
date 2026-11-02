"""视觉模型客户端：看懂学科示意图。

OCR 解决「图里写了什么字」，这里解决「这张图在画什么」——
几何辅助线、受力方向、实验装置的连接关系，这些信息 OCR 捞不出来，
但对 Agent 讲题是必需的。只对「文字为主的截图」跳过，避免白花调用。

接口同样是 OpenAI 兼容的 ``POST {base_url}/chat/completions``，消息体用
``image_url``（base64 data URL）传图，qwen-vl、GLM-4V、GPT-4o、
vLLM / Ollama 部署的本地视觉模型都吃这一套。没有单独配置时回落 LLM_* 配置。

**本地部署是主路径，不是备选。** 数据团队在自己机器上跑视觉模型时，有三件事
必须由客户端负责，不能推给客户去查环境变量：

1. 内网地址不走代理。部署机常设 HTTP_PROXY，代理够不到 127.0.0.1 或局域网
   GPU 机器，表现成「模型明明起着却连接失败」（见 app/services/egress.py）。
2. 本地推理串行。一张卡同时跑两张图的视觉编码，多数部署直接 OOM；
   排队比失败好，而且失败重试只会更慢。
3. 送进去的图先等比缩小。视觉模型的成本按像素走，本机显卡则直接换算成等待时间。
"""

from __future__ import annotations

import base64
import io
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from app.config import Settings
from app.integrations.llm import extract_json
from app.services import egress

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}
MAX_ATTEMPTS = 2
MAX_IMAGE_BYTES = 15 * 1024 * 1024
SUPPORTED_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

# 本地部署多数是单卡，两张图并行编码就会抢显存。串行只影响吞吐，
# 抢显存是直接失败，所以这条锁对本地端点恒定生效。
_local_infer_lock = threading.Lock()

SYSTEM_PROMPT = (
    "你是学科资料的图片分析助手。看懂图里的内容：几何图形的结构与辅助线、"
    "物理示意图的受力与方向、化学实验装置的仪器与连接、函数图象的特征，"
    "以及图中的文字标注与公式（公式用 LaTeX）。"
    "只描述图里实际画出的内容，不要推测题目意图，不要编造看不清的细节。"
    '只返回 JSON：{"kind": "diagram|text|mixed", '
    '"description": "对图的完整描述，包含文字标注与公式", "confidence": 0-100}。'
    "kind 判断标准：diagram 以图形为主；text 以文字段落为主；mixed 两者都占相当比重。"
)


class VisionError(RuntimeError):
    """视觉模型不可用或返回内容不可解析。"""


@dataclass(slots=True)
class VisionReport:
    kind: str
    description: str
    confidence: int
    model: str
    # 这条描述是本机模型给的还是云端给的。写进 metadata 后，
    # 「哪段内容是模型补的、当时跑在哪里」都能回溯。
    location: str = "cloud"


def _prepare_image(path: Path, max_side: int) -> tuple[bytes, str]:
    """读图并等比缩小，返回（字节，mime）。

    缩放依赖 Pillow。基础安装不含它（Pillow 随 `[ocr]` 一起进来），
    所以没装时按原图送——宁可慢一点、贵一点，也不要让「看图」这一步直接失败。
    """
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise VisionError(f"视觉模型不支持 {suffix} 格式")
    data = path.read_bytes()
    if len(data) > MAX_IMAGE_BYTES:
        raise VisionError("图片超过 15MB，视觉模型不处理这么大的原图")
    mime = "image/png" if suffix == ".png" else "image/jpeg"
    if max_side <= 0:
        return data, mime

    try:
        from PIL import Image  # noqa: PLC0415 - 可选依赖，与 [ocr] 一起装
    except ImportError:
        return data, mime

    try:
        with Image.open(path) as image:
            width, height = image.size
            longest = max(width, height)
            if longest <= max_side:
                return data, mime
            ratio = max_side / longest
            size = (max(1, round(width * ratio)), max(1, round(height * ratio)))
            resized = image.convert("RGB").resize(size, Image.LANCZOS)
            buffer = io.BytesIO()
            resized.save(buffer, format="JPEG", quality=88, optimize=True)
            return buffer.getvalue(), "image/jpeg"
    except Exception as exc:  # noqa: BLE001 - 缩图失败不该阻断分析
        logger.warning("图片缩放失败，按原图送视觉模型：%s", exc)
        return data, mime


def _load_image_data_url(path: Path, max_side: int) -> str:
    data, mime = _prepare_image(path, max_side)
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


class VisionClient:
    """同步客户端。处理任务跑在后台线程里，同步写法最省心。"""

    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None) -> None:
        # 视觉模型常与文本模型分开部署，所以三项都允许单独覆盖。
        self.model = (settings.vision_model or settings.llm_model).strip()
        self.base_url = (settings.vision_base_url or settings.llm_base_url).strip().rstrip("/")
        self.api_key = settings.vision_api_key or settings.llm_api_key
        self.timeout = settings.vision_timeout_seconds
        self.max_side = settings.vision_max_side
        self._transport = transport

    @property
    def available(self) -> bool:
        return bool(self.model and self.base_url)

    @property
    def label(self) -> str:
        return self.model or "未配置视觉模型"

    @property
    def local(self) -> bool:
        """跑在本机/内网。决定要不要绕开代理、要不要串行。"""
        return egress.is_local_endpoint(self.base_url)

    @property
    def location(self) -> str:
        return "local" if self.local else "cloud"

    def describe(self, image_path: Path, *, hint: str = "") -> VisionReport:
        if not self.available:
            raise VisionError("尚未配置视觉模型接口")

        data_url = _load_image_data_url(image_path, self.max_side)
        user_text = "请分析这张图片。" + (f"背景信息：{hint}" if hint else "")
        payload = {
            "model": self.model,
            "temperature": 0.1,
            "max_tokens": 1200,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_text},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                },
            ],
        }
        url = f"{self.base_url}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        last_error = "未知错误"
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self._post(url, payload, headers)
            except httpx.HTTPError as exc:
                last_error = f"连接视觉模型失败：{exc}"
            else:
                if response.status_code == 200:
                    return self._parse(response)
                last_error = f"视觉模型返回 {response.status_code}：{response.text[:200]}"
                if response.status_code not in RETRYABLE_STATUS:
                    raise VisionError(last_error)
            if attempt < MAX_ATTEMPTS:
                time.sleep(0.8 * attempt)

        raise VisionError(last_error)

    def _post(
        self, url: str, payload: dict, headers: dict
    ) -> httpx.Response:
        """本地端点直连（trust_env=False）并串行；云端按默认并发。"""
        if self.local:
            with _local_infer_lock:
                return self._send(url, payload, headers)
        return self._send(url, payload, headers)

    def _send(self, url: str, payload: dict, headers: dict) -> httpx.Response:
        with httpx.Client(
            timeout=self.timeout,
            transport=self._transport,
            # 本机与内网地址强制直连：部署机上的 HTTP_PROXY 够不到 127.0.0.1，
            # 走代理只会得到「模型明明起着却连不上」。
            trust_env=not self.local,
        ) as client:
            return client.post(url, json=payload, headers=headers)

    def _parse(self, response: httpx.Response) -> VisionReport:
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise VisionError("视觉模型返回结构异常") from exc
        if not isinstance(content, str) or not content.strip():
            raise VisionError("视觉模型返回了空内容")
        try:
            data = extract_json(content)
        except Exception as exc:  # noqa: BLE001 - LLMError 也要归一成 VisionError
            raise VisionError(f"视觉模型返回的内容不是可解析的 JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise VisionError("视觉模型返回的 JSON 不是对象")

        description = str(data.get("description") or "").strip()
        if not description:
            raise VisionError("视觉模型没有给出图片描述")
        kind = str(data.get("kind") or "mixed").strip().lower()
        if kind not in {"diagram", "text", "mixed"}:
            kind = "mixed"
        try:
            confidence = max(0, min(100, int(float(data.get("confidence") or 60))))
        except (TypeError, ValueError):
            confidence = 60
        return VisionReport(
            kind=kind,
            description=description,
            confidence=confidence,
            model=self.model,
            location=self.location,
        )


def build_client(
    settings: Settings, *, transport: httpx.BaseTransport | None = None
) -> VisionClient | None:
    """按配置决定是否启用。不配置就如实返回 None，调用方跳过视觉步骤。"""
    if not settings.vision_enabled:
        return None
    client = VisionClient(settings, transport=transport)
    if not client.available:
        logger.warning(
            "VISION_ENABLED 为真，但缺少 VISION_BASE_URL / VISION_MODEL（或可回落的 LLM 配置）"
        )
        return None
    if settings.local_only and client.location == "cloud":
        logger.warning(
            "LOCAL_ONLY 已开启，但视觉模型地址 %s 不是本机/内网，本次跳过画面理解",
            client.base_url,
        )
        return None
    return client


def describe_available(settings: Settings | None) -> bool:
    if settings is None or not settings.vision_enabled:
        return False
    base_url = (settings.vision_base_url or settings.llm_base_url).strip()
    if not (
        (settings.vision_model or settings.llm_model).strip()
        and base_url
    ):
        return False
    return not egress.blocked(base_url, local_only=settings.local_only)


def metadata_from(report: VisionReport) -> dict[str, object]:
    """给 metadata_json.vision 用的精简结构。描述是模型生成的，必须带着模型名。"""
    return {
        "engine": "vision",
        "model": report.model,
        "kind": report.kind,
        "confidence": report.confidence,
        "location": report.location,
        "description": report.description,
    }
