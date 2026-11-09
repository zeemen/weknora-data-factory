"""百度智能云「文档解析（Unlimited-OCR 2）」远程适配层。

为什么要在 PaddleOCR 之外再加一个引擎：

PaddleOCR 把页面切成一行行文字返回，段落、标题层级、表格和公式都要靠事后
的几何与标点规则去猜。教材里的 `a² + b² = c²` 出来常常是 `a2 + b2 = c2`，
一张三列表格变成十几行散字 —— 提分 Agent 拿到这种正文，会把题讲错。
Unlimited-OCR 直接返回带标题层级的 Markdown、LaTeX 公式与 Markdown 表格，
并且用 `merge_text` 标记跨页接续的段落，正好补上这三处。

代价必须写在代码里，不能只写在推广文档里：

1. **正文会被重排。** 端到端视觉模型不是逐字转录，它理解版面后重新组织输出，
   极端情况会补字、漏字、把图注并进正文。产品对 Agent 的承诺是「每句话都能
   回溯原文」，所以云端结果一律带「识别」标记与更低的置信度，且仅在图片、
   扫描页上使用 —— 有文字层的 PDF 仍然走原生抽取，绝不拿模型输出替换原文。
2. **数据出内网。** 教材版权页、馆藏未公开档案不适合送云端，此时把
   `OCR_ENGINE` 设成 `paddle` 即可完全走本地。
3. **按页计费。** 所以按内容 sha256 落盘缓存：同一份文件重复处理不再重复计费，
   这对「每周同步」这种高频场景是必需的。
4. **没有逐行置信度。** 视觉模型只给结果不给分数，本模块不编造分数，
   统一用低于原生文字层的固定值，并在能力接口里如实说明。

接口是异步任务式：提交拿 `task_id`，再按 5–10 秒轮询 `status`，
成功后从 `parse_result_url` 下载 JSON。两个接口都是 2 QPS，所以这里做了
进程内节流，多任务并发时排队而不是被限流。
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

ENGINE = "unlimited-ocr"
MODEL_LABEL = "Unlimited-OCR 2"

TOKEN_PATH = "/oauth/2.0/token"
TASK_PATH = "/rest/2.0/brain/online/v2/unlimited-ocr-parser/task"
QUERY_PATH = "/rest/2.0/brain/online/v2/unlimited-ocr-parser/task/query"

# 官方上限：file_data（base64）不超过 50MB，图片不超过 10MB。
# 超过就得改用 file_url，而我们要么有本地文件、要么没有可公网访问的地址，
# 所以只在本地文件超限时如实报错，让用户自己压一下。
INLINE_MAX_BYTES = 50 * 1024 * 1024
IMAGE_MAX_BYTES = 10 * 1024 * 1024
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff", ".gif", ".ico", ".svg"}

# 提交与查询各 2 QPS。留一点余量，宁可排队也别被限流后重试。
MIN_REQUEST_INTERVAL = 0.55

# 版式里不承载正文的元素。页眉页脚与页码正是我们已有的 `_is_page_noise`
# 想尽办法要丢掉的东西，这里在源头就扔掉。
SKIP_LAYOUT_TYPES = {"header", "footer", "page_number", "seal"}

# 视觉模型不给逐行置信度。取一个低于原生文字层（78）的固定值：
# 原生 PDF 文字层是确定的，OCR 结果不是，云端重排过的正文更不是。
DEFAULT_CONFIDENCE = 72

_token_lock = threading.Lock()
_tokens: dict[tuple[str, str], tuple[str, float]] = {}
_throttle_lock = threading.Lock()
_last_request_at = 0.0
# 测试注入用。与 LLMClient 的做法一致：生产路径永远是 None。
_transport: httpx.BaseTransport | None = None
# 测试时把轮询间隔压到 0，否则每个用例都要真等几秒。
_poll_override: float | None = None


class UnlimitedOcrError(Exception):
    """云端识别不可用或调用失败。上层据此回退本地引擎，不能静默产出空结果。"""


@dataclass(slots=True)
class OcrBlock:
    """一个逻辑块。跨页合并后，一个块可能横跨 start_page..end_page。"""

    kind: str
    text: str
    level: int = 0
    start_page: int = 1
    end_page: int = 1
    order: int = 0
    merged: bool = False

    def markdown(self) -> str:
        if self.kind == "title":
            return f"{'#' * max(1, min(self.level or 1, 6))} {self.text}"
        return self.text


@dataclass(slots=True)
class OcrPage:
    page_num: int
    blocks: list[OcrBlock] = field(default_factory=list)

    def markdown(self) -> str:
        return "\n\n".join(block.markdown() for block in self.blocks if block.text.strip())

    @property
    def merged_count(self) -> int:
        return sum(1 for block in self.blocks if block.merged)


@dataclass(slots=True)
class DocumentResult:
    """一份文件的解析结果。

    `pages` 为空而 `whole_markdown` 有值时，说明只拿到了整篇 Markdown
    （官方没给 `parse_result_url`），此时无法给出页码定位，上层应如实降级。
    """

    pages: list[OcrPage] = field(default_factory=list)
    whole_markdown: str | None = None
    page_count: int = 0
    cost_pages: int = 0
    cached: bool = False
    engine: str = ENGINE
    model: str = MODEL_LABEL
    task_id: str | None = None

    def page(self, page_num: int) -> OcrPage | None:
        for page in self.pages:
            if page.page_num == page_num:
                return page
        return None

    @property
    def merged_blocks(self) -> int:
        return sum(page.merged_count for page in self.pages)


def reset() -> None:
    """测试用：清掉 token 缓存、节流状态与注入的 transport。"""
    global _last_request_at, _transport, _poll_override
    with _token_lock:
        _tokens.clear()
    with _throttle_lock:
        _last_request_at = 0.0
    _transport = None
    _poll_override = None


def configure(
    *,
    transport: httpx.BaseTransport | None = None,
    poll_interval: float | None = None,
) -> None:
    """测试入口：注入假 transport，并把轮询间隔压到 0。"""
    global _transport, _poll_override
    _transport = transport
    if poll_interval is not None:
        _poll_override = poll_interval


def available(settings: Settings | None) -> bool:
    """只判断凭据/服务是否就绪，不发网络请求 —— 能力接口要能毫秒级返回。

    `LOCAL_ONLY=true` 时云端识别视为不可用（出内网）；但自托管的本地后端
    仍在团队内网/本机，不算出网，所以放行 —— 这正是产品「加工在本地」的初衷。
    """
    if settings is None:
        return False
    if settings.unlimited_ocr_backend == "local":
        from app.services import local_unlimited_ocr

        return local_unlimited_ocr.available(settings)
    if settings.local_only:
        return False
    return bool(settings.baidu_ocr_api_key.strip() and settings.baidu_ocr_secret_key.strip())


def describe(settings: Settings | None) -> dict[str, Any]:
    if settings is not None and settings.unlimited_ocr_backend == "local":
        from app.services import local_unlimited_ocr

        return local_unlimited_ocr.describe(settings)
    if settings is not None and settings.local_only:
        return {
            "available": False,
            "engine": ENGINE,
            "label": "云端识别已关闭",
            "hint": (
                "LOCAL_ONLY=true，云端识别不会发起任何请求。"
                "图片与扫描件改由本地 OCR 处理（需要安装 [ocr] 可选依赖）。"
            ),
            "lang": "auto",
            "long_document": False,
            "location": "cloud",
        }
    if not available(settings):
        return {
            "available": False,
            "engine": ENGINE,
            "label": "未配置云端识别",
            "hint": (
                "配置 BAIDU_OCR_API_KEY / BAIDU_OCR_SECRET_KEY 后，"
                "扫描件与图片可还原公式、表格与标题层级。"
            ),
            "lang": "auto",
            "long_document": False,
            "location": "cloud",
        }
    return {
        "available": True,
        "engine": ENGINE,
        "label": MODEL_LABEL,
        "hint": (
            "公式转 LaTeX、表格转 Markdown、跨页段落自动合并。"
            "正文由云端模型重排，不等于逐字转录，重要内容建议抽查。"
        ),
        "lang": "auto",
        "long_document": True,
        "location": "cloud",
    }


def _client(timeout: float) -> httpx.Client:
    # 云端接口要走代理，trust_env 保持默认 True（本机回环才需要关）。
    return httpx.Client(timeout=timeout, transport=_transport)


def _throttle() -> None:
    """把请求间隔拉开到 0.55 秒，避免多任务并发时撞上 2 QPS 的限制。"""
    global _last_request_at
    if _poll_override is not None:
        return
    with _throttle_lock:
        now = time.monotonic()
        wait = MIN_REQUEST_INTERVAL - (now - _last_request_at)
        if wait > 0:
            time.sleep(wait)
        _last_request_at = time.monotonic()


def _access_token(settings: Settings) -> str:
    """access_token 有效期 30 天，缓存到内存即可。提前一小时换，避免用到过期的那一秒。"""
    key = (settings.baidu_ocr_base_url.rstrip("/"), settings.baidu_ocr_api_key)
    with _token_lock:
        cached = _tokens.get(key)
        if cached and time.monotonic() < cached[1]:
            return cached[0]

        url = f"{key[0]}{TOKEN_PATH}"
        try:
            with _client(settings.baidu_ocr_timeout_seconds) as client:
                response = client.get(
                    url,
                    params={
                        "grant_type": "client_credentials",
                        "client_id": settings.baidu_ocr_api_key,
                        "client_secret": settings.baidu_ocr_secret_key,
                    },
                )
        except httpx.HTTPError as exc:
            raise UnlimitedOcrError(f"获取 access_token 失败：{exc}") from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise UnlimitedOcrError(
                f"获取 access_token 返回了非 JSON 内容（HTTP {response.status_code}）"
            ) from exc

        token = payload.get("access_token")
        if not token:
            detail = payload.get("error_description") or payload.get("error") or payload
            raise UnlimitedOcrError(f"获取 access_token 被拒绝：{detail}")

        expires_in = float(payload.get("expires_in") or 2_592_000)
        _tokens[key] = (str(token), time.monotonic() + max(60.0, expires_in - 3600))
        return str(token)


def _form_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return json.dumps(list(value))
    return str(value)


def _submit(
    path: Path,
    data: bytes,
    settings: Settings,
    page_filter: list[int] | None,
    file_name: str | None = None,
) -> str:
    is_image = path.suffix.lower() in IMAGE_EXTENSIONS
    limit = IMAGE_MAX_BYTES if is_image else INLINE_MAX_BYTES
    if len(data) > limit:
        raise UnlimitedOcrError(
            f"{path.name} 有 {len(data) / 1024 / 1024:.1f}MB，超过云端识别单文件 "
            f"{limit // 1024 // 1024}MB 的上限，请压缩或拆分后重试。"
        )

    token = _access_token(settings)
    form: dict[str, Any] = {
        "file_data": base64.b64encode(data).decode(),
        # 存档文件名是 uuid + 后缀，能过格式校验，但排查问题时看不出是哪份资料；
        # 调用方给了原始文件名就用原始的。
        "file_name": file_name or path.name,
        # 教材翻拍、展陈照片经常轻微倾斜，交给服务端校正比我们自己转更稳。
        "angle_adjust": True,
        "angle_mode": "direction",
        "erase_watermark": settings.baidu_ocr_erase_watermark,
    }
    if page_filter:
        # 页码从 0 开始。只送真正需要识别的页，避免为已有文字层的页重复付费。
        form["page_filter"] = sorted({int(index) for index in page_filter})

    _throttle()
    url = f"{settings.baidu_ocr_base_url.rstrip('/')}{TASK_PATH}"
    try:
        with _client(settings.baidu_ocr_timeout_seconds) as client:
            response = client.post(
                url,
                params={"access_token": token},
                data={key: _form_value(value) for key, value in form.items()},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
    except httpx.HTTPError as exc:
        raise UnlimitedOcrError(f"提交识别任务失败：{exc}") from exc

    payload = _json(response, "提交识别任务")
    task_id = (payload.get("result") or {}).get("task_id")
    if not task_id:
        raise UnlimitedOcrError(f"提交识别任务没有返回 task_id：{_error_text(payload)}")
    return str(task_id)


def _json(response: httpx.Response, action: str) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise UnlimitedOcrError(f"{action}返回了非 JSON 内容（HTTP {response.status_code}）") from exc
    if not isinstance(payload, dict):
        raise UnlimitedOcrError(f"{action}返回了意外的结构：{payload!r}")
    return payload


def _error_text(payload: dict[str, Any]) -> str:
    code = payload.get("error_code")
    message = payload.get("error_msg") or ""
    if code in (0, "0", None) and not message:
        return "未知错误"
    return f"{code} {message}".strip()


def _poll(task_id: str, settings: Settings) -> dict[str, Any]:
    """轮询到终态。超时不等于失败 —— 保留 task_id 让用户能继续查，别重复提交。"""
    interval = _poll_override if _poll_override is not None else settings.baidu_ocr_poll_seconds
    deadline = time.monotonic() + settings.baidu_ocr_max_wait_seconds
    url = f"{settings.baidu_ocr_base_url.rstrip('/')}{QUERY_PATH}"

    while True:
        _throttle()
        token = _access_token(settings)
        try:
            with _client(settings.baidu_ocr_timeout_seconds) as client:
                response = client.post(
                    url,
                    params={"access_token": token},
                    data={"task_id": task_id},
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
        except httpx.HTTPError as exc:
            raise UnlimitedOcrError(f"查询识别结果失败：{exc}") from exc

        payload = _json(response, "查询识别结果")
        result = payload.get("result") or {}
        status = str(result.get("status") or "").strip()

        if status == "success":
            return result
        if status == "failed":
            reason = result.get("task_error") or _error_text(payload)
            raise UnlimitedOcrError(f"云端解析失败：{reason}")
        if time.monotonic() >= deadline:
            raise UnlimitedOcrError(
                f"云端解析超时（task_id={task_id}，状态 {status or '未知'}）。"
                "结果不会丢，可稍后用该 task_id 继续查询。"
            )
        time.sleep(max(0.2, interval))


def _download(url: str, settings: Settings, action: str) -> Any:
    try:
        with _client(settings.baidu_ocr_timeout_seconds) as client:
            response = client.get(url)
    except httpx.HTTPError as exc:
        raise UnlimitedOcrError(f"下载{action}失败：{exc}") from exc
    if response.status_code >= 400:
        raise UnlimitedOcrError(f"下载{action}失败：HTTP {response.status_code}")
    return response


def _title_level(layout: dict[str, Any]) -> int:
    """`sub_type` 形如 title_1 / title_2，直接对应 Markdown 的 # 层级。"""
    sub_type = str(layout.get("sub_type") or "").strip().lower()
    if sub_type.startswith("title_"):
        digits = sub_type[6:]
        if digits.isdigit():
            return max(1, min(int(digits), 6))
    return 1


def _block_from_layout(
    layout: dict[str, Any],
    tables: dict[str, str],
    page_num: int,
    order: int,
) -> OcrBlock | None:
    kind = str(layout.get("type") or "text").strip()
    if kind in SKIP_LAYOUT_TYPES:
        return None

    text = str(layout.get("text") or "").strip()
    if kind == "table":
        # tables[] 里的 markdown 带表头与分隔行，是切分器认得的格式；
        # layout.text 常常是把单元格拼成一行的结果，保留列结构才不丢信息。
        text = tables.get(str(layout.get("layout_id") or "")) or text
    if not text:
        return None

    return OcrBlock(
        kind=kind,
        text=text,
        level=_title_level(layout) if kind == "title" else 0,
        start_page=page_num,
        end_page=page_num,
        order=order,
    )


def _assemble(raw_pages: list[dict[str, Any]]) -> list[OcrPage]:
    """把页面版式还原成逻辑块，并按 `merge_text` 合并跨页段落。

    跨页合并是选这个引擎的主要理由之一：一章教材扫 5 页，逐页识别会把
    一个知识点切成 5 段，交付给 Agent 的正文永远读不通。
    """
    per_page: dict[int, list[OcrBlock]] = {}
    order = 0
    pending: OcrBlock | None = None

    def flush() -> None:
        nonlocal pending
        if pending is not None:
            per_page.setdefault(pending.start_page, []).append(pending)
            pending = None

    for raw in raw_pages:
        try:
            page_num = int(raw.get("page_num") or 0) + 1
        except (TypeError, ValueError):
            page_num = 1
        tables = {
            str(table.get("layout_id") or ""): str(table.get("markdown") or "").strip()
            for table in raw.get("tables") or []
            if isinstance(table, dict)
        }

        for layout in raw.get("layouts") or []:
            if not isinstance(layout, dict):
                continue
            merge = str(layout.get("merge_text") or "").strip()
            order += 1
            block = _block_from_layout(layout, tables, page_num, order)
            if block is None:
                continue

            if merge == "begin":
                flush()
                pending = block
                continue
            if merge == "inner":
                if pending is None:
                    pending = block
                else:
                    pending.text = f"{pending.text}{block.text}"
                    pending.end_page = page_num
                    pending.merged = True
                continue
            if merge == "end":
                if pending is None:
                    pending = block
                else:
                    pending.text = f"{pending.text}{block.text}"
                    pending.end_page = page_num
                    pending.merged = True
                    flush()
                continue

            flush()
            per_page.setdefault(page_num, []).append(block)

    flush()
    pages = [
        OcrPage(page_num=number, blocks=sorted(blocks, key=lambda item: item.order))
        for number, blocks in sorted(per_page.items())
    ]
    return pages


def _cache_path(cache_dir: Path | None, digest: str, page_filter: list[int] | None) -> Path | None:
    if cache_dir is None:
        return None
    suffix = "all" if not page_filter else hashlib.sha256(
        json.dumps(sorted(page_filter)).encode()
    ).hexdigest()[:12]
    return cache_dir / "unlimited" / f"{digest[:32]}-{suffix}.json"


def _serialize(document: DocumentResult) -> dict[str, Any]:
    return {
        "engine": document.engine,
        "model": document.model,
        "page_count": document.page_count,
        "cost_pages": document.cost_pages,
        "task_id": document.task_id,
        "whole_markdown": document.whole_markdown,
        "pages": [
            {
                "page_num": page.page_num,
                "blocks": [
                    {
                        "kind": block.kind,
                        "text": block.text,
                        "level": block.level,
                        "start_page": block.start_page,
                        "end_page": block.end_page,
                        "order": block.order,
                        "merged": block.merged,
                    }
                    for block in page.blocks
                ],
            }
            for page in document.pages
        ],
    }


def _deserialize(payload: dict[str, Any]) -> DocumentResult:
    pages: list[OcrPage] = []
    for raw_page in payload.get("pages") or []:
        blocks = [
            OcrBlock(
                kind=str(item.get("kind") or "text"),
                text=str(item.get("text") or ""),
                level=int(item.get("level") or 0),
                start_page=int(item.get("start_page") or 1),
                end_page=int(item.get("end_page") or 1),
                order=int(item.get("order") or 0),
                merged=bool(item.get("merged")),
            )
            for item in raw_page.get("blocks") or []
        ]
        pages.append(OcrPage(page_num=int(raw_page.get("page_num") or 1), blocks=blocks))
    return DocumentResult(
        pages=pages,
        whole_markdown=payload.get("whole_markdown"),
        page_count=int(payload.get("page_count") or 0),
        cost_pages=int(payload.get("cost_pages") or 0),
        cached=True,
        engine=str(payload.get("engine") or ENGINE),
        model=str(payload.get("model") or MODEL_LABEL),
        task_id=payload.get("task_id"),
    )


def parse_file(
    path: Path,
    settings: Settings,
    *,
    page_filter: list[int] | None = None,
    cache_dir: Path | None = None,
    file_name: str | None = None,
) -> DocumentResult:
    """解析一份文件（入口，按后端分发）。

    `UNLIMITED_OCR_BACKEND=local` 时走自托管本地服务；否则走百度智能云。
    `page_filter` 是从 0 开始的页码列表，只对 PDF 有效。混合型 PDF 里只把
    没有文字层的页送去识别，既有文字层又省页数。
    """
    if settings.unlimited_ocr_backend == "local":
        from app.services import local_unlimited_ocr

        return local_unlimited_ocr.parse_file(
            path,
            settings,
            page_filter=page_filter,
            cache_dir=cache_dir,
            file_name=file_name,
        )
    return _parse_cloud(
        path,
        settings,
        page_filter=page_filter,
        cache_dir=cache_dir,
        file_name=file_name,
    )


def _parse_cloud(
    path: Path,
    settings: Settings,
    *,
    page_filter: list[int] | None = None,
    cache_dir: Path | None = None,
    file_name: str | None = None,
) -> DocumentResult:
    """解析一份文件（百度智能云端实现）。

    `page_filter` 是从 0 开始的页码列表，只对 PDF 有效。混合型 PDF 里只把
    没有文字层的页送去识别，既有文字层又省页数。
    """
    if not available(settings):
        raise UnlimitedOcrError(
            "未配置云端识别凭据，请设置 BAIDU_OCR_API_KEY 与 BAIDU_OCR_SECRET_KEY。"
        )

    data = path.read_bytes()
    if not data:
        raise UnlimitedOcrError(f"{path.name} 是空文件")
    digest = hashlib.sha256(data).hexdigest()

    cache_file = _cache_path(cache_dir, digest, page_filter)
    if cache_file is not None and cache_file.exists():
        try:
            cached = _deserialize(json.loads(cache_file.read_text(encoding="utf-8")))
            logger.info("复用云端识别缓存：%s（%d 页）", path.name, cached.page_count)
            return cached
        except (ValueError, KeyError, TypeError) as exc:
            # 缓存坏了不能当成功用，删掉重跑。
            logger.warning("识别缓存损坏，重新解析：%s", exc)
            cache_file.unlink(missing_ok=True)

    task_id = _submit(path, data, settings, page_filter, file_name)
    result = _poll(task_id, settings)

    document = DocumentResult(
        page_count=int(result.get("cost_page_num") or 0),
        cost_pages=int(result.get("cost_page_num") or 0),
        task_id=task_id,
    )

    parse_url = str(result.get("parse_result_url") or "").strip()
    markdown_url = str(result.get("markdown_url") or "").strip()

    if parse_url:
        response = _download(parse_url, settings, "解析结果")
        try:
            payload = response.json()
        except ValueError as exc:
            raise UnlimitedOcrError("解析结果不是合法 JSON") from exc
        document.pages = _assemble(list(payload.get("pages") or []))
        document.page_count = document.page_count or len(document.pages)
        if not document.pages and markdown_url:
            document.whole_markdown = _fetch_markdown(markdown_url, settings)
    elif markdown_url:
        # 没有结构化结果时退到整篇 Markdown：内容还在，只是给不出页码定位。
        document.whole_markdown = _fetch_markdown(markdown_url, settings)
    else:
        raise UnlimitedOcrError("云端解析成功但没有返回结果地址")

    if not document.pages and not document.whole_markdown:
        raise UnlimitedOcrError("云端解析结果为空，可能这份文件没有可识别的文字")

    if cache_file is not None and settings.baidu_ocr_cache:
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(
                json.dumps(_serialize(document), ensure_ascii=False), encoding="utf-8"
            )
        except OSError as exc:
            # 缓存写不进去不影响本次结果，只是下次要再付一次费。
            logger.warning("写入识别缓存失败：%s", exc)

    logger.info(
        "云端识别完成：%s，%d 页，跨页合并 %d 段",
        path.name,
        document.page_count,
        document.merged_blocks,
    )
    return document


def _fetch_markdown(url: str, settings: Settings) -> str | None:
    response = _download(url, settings, "Markdown 结果")
    text = response.text.strip()
    return text or None
