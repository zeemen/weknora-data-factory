"""OpenAI 兼容的大模型客户端。

不绑定具体厂商：只要接口是 ``POST {base_url}/chat/completions`` 就能用
（DeepSeek、通义、Kimi、vLLM、Ollama 的 /v1 网关都符合）。
模型返回的 JSON 常常夹带代码块或解释文字，这里统一做宽松解析，
解析失败视作调用失败，由上层降级到确定性规则，而不是让整个批次失败。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}
MAX_ATTEMPTS = 3


class LLMError(RuntimeError):
    """模型不可用或返回内容不可解析。"""


@dataclass(slots=True)
class LLMReply:
    data: Any
    model: str
    usage: dict[str, int] = field(default_factory=dict)


def extract_json(text: str) -> Any:
    """从模型输出里取出第一个完整 JSON 值。

    模型常见的三种“越界”：包了 ```json 代码块、前后带解释性文字、
    输出多个 JSON 对象。这里只认第一个可解析的值，其余忽略。
    """
    cleaned = text.strip()
    if cleaned.startswith("```"):
        # 去掉首行 ``` 或 ```json 以及结尾的 ```
        lines = cleaned.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    decoder = json.JSONDecoder()
    for index, char in enumerate(cleaned):
        if char not in "{[":
            continue
        try:
            value, _ = decoder.raw_decode(cleaned[index:])
        except json.JSONDecodeError:
            continue
        return value
    raise LLMError("模型返回的内容不是可解析的 JSON")


class LLMClient:
    """同步客户端。处理任务本身跑在后台线程里，同步反而是最省心的写法。"""

    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None) -> None:
        self.model = settings.llm_model.strip()
        self.base_url = settings.llm_base_url.strip().rstrip("/")
        self.api_key = settings.llm_api_key
        self.temperature = settings.llm_temperature
        self.timeout = settings.llm_timeout_seconds
        self.units_per_call = max(1, settings.llm_units_per_call)
        self.max_units = max(1, settings.llm_max_units)
        self._transport = transport

    @property
    def available(self) -> bool:
        return bool(self.model and self.base_url)

    @property
    def label(self) -> str:
        return self.model or "未配置模型"

    def complete_json(
        self,
        *,
        system: str,
        user: str,
        max_tokens: int = 2000,
        temperature: float | None = None,
    ) -> LLMReply:
        if not self.available:
            raise LLMError("尚未配置大模型接口")

        payload = {
            "model": self.model,
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        url = f"{self.base_url}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        last_error = "未知错误"
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                with httpx.Client(timeout=self.timeout, transport=self._transport) as client:
                    response = client.post(url, json=payload, headers=headers)
            except httpx.HTTPError as exc:
                last_error = f"连接模型接口失败：{exc}"
            else:
                if response.status_code == 200:
                    return self._parse(response)
                last_error = f"模型接口返回 {response.status_code}：{response.text[:200]}"
                if response.status_code not in RETRYABLE_STATUS:
                    raise LLMError(last_error)
            if attempt < MAX_ATTEMPTS:
                time.sleep(0.8 * attempt)

        raise LLMError(last_error)

    def _parse(self, response: httpx.Response) -> LLMReply:
        try:
            body = response.json()
        except ValueError as exc:
            raise LLMError("模型接口返回的不是 JSON") from exc
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError("模型接口返回结构异常") from exc
        if not isinstance(content, str) or not content.strip():
            raise LLMError("模型返回了空内容")
        return LLMReply(
            data=extract_json(content),
            model=body.get("model") or self.model,
            usage=body.get("usage") or {},
        )


def build_client(settings: Settings) -> LLMClient | None:
    """按配置决定是否启用。关掉开关就退回规则抽取，不需要改代码。"""
    if not settings.llm_enabled:
        return None
    client = LLMClient(settings)
    if not client.available:
        logger.warning("LLM_ENABLED 为真，但缺少 LLM_BASE_URL 或 LLM_MODEL，已退回规则抽取")
        return None
    return client
