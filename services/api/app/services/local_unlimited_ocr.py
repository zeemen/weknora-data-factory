"""自托管 Unlimited-OCR 2 本地后端适配层。

unlimited-ocr2-webui 这类部署包把百度开源的 Unlimited-OCR 2 模型跑在团队自己的
GPU 服务器上（Ubuntu + NVIDIA + 定制 SGLang），对外暴露一套 Web 任务接口。
本模块让中台把「云端识别」指向这台内网服务器，从而：免费、原件不出内网、
且和云端同一套模型权重（公式转 LaTeX、表格转 Markdown、跨页合并都还在）。

接口契约（已对照 unlimited-ocr2-webui 的 app.py 核对）：
  POST /api/jobs                      multipart: files + mode/dpi/tokens_per_page/page_range
                                     -> {"id": "<32hex>"}
  GET  /api/jobs/{id}                 -> snapshot，status ∈ queued/running/completed/failed/cancelled
  GET  /api/jobs/{id}/page-result/{n} (n 从 1 开始) -> {page, raw, markdown, text}

注意：这些是「本机（macOS）跑不了该模型」前提下写出的接线，未经过真实 GPU
服务器验证。逻辑已用 mock transport 单测锁住；真实部署时对着 webui 的实际返回
再核一遍字段名（尤其 page-range 格式与 page-result 的页码口径）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings
from app.services import egress
from app.services.unlimited_ocr import (
    ENGINE,
    MODEL_LABEL,
    DocumentResult,
    OcrBlock,
    OcrPage,
    UnlimitedOcrError,
)

logger = logging.getLogger(__name__)

# 测试注入用：与云端模块一致，生产路径永远是 None。
_transport: httpx.BaseTransport | None = None
_poll_override: float | None = None
_last_request_at = 0.0
_throttle_lock = threading.Lock()
# 本地单 worker 串行，接口也建议错开一点，避免和 webui 自身队列抢。
MIN_REQUEST_INTERVAL = 0.2


def reset() -> None:
    """测试用：清掉注入的 transport 与轮询覆盖。"""
    global _transport, _poll_override, _last_request_at
    _transport = None
    _poll_override = None
    _last_request_at = 0.0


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
    """自托管服务是否就绪，不发网络请求。

    LOCAL_ONLY=true 时，只要地址是内网/本机就放行（它不出内网）；若误配成
    公网地址则拒绝 —— 不能让「本地后端」成为悄悄出网的口子。
    """
    if settings is None:
        return False
    url = (settings.local_unlimited_ocr_base_url or "").strip()
    if not url:
        return False
    if settings.local_only and egress.location_of(url) == "cloud":
        return False
    return True


def describe(settings: Settings | None) -> dict[str, Any]:
    url = (settings.local_unlimited_ocr_base_url or "").strip() if settings else ""
    if settings is not None and settings.local_only and url and egress.location_of(url) == "cloud":
        return {
            "available": False,
            "engine": ENGINE,
            "label": "本地识别地址非法",
            "hint": "LOCAL_ONLY=true，但本地 Unlimited-OCR 地址不是本机/内网，已跳过。",
            "lang": "auto",
            "long_document": True,
            "location": "off",
        }
    if not available(settings):
        return {
            "available": False,
            "engine": ENGINE,
            "label": "未配置本地识别",
            "hint": (
                "UNLIMITED_OCR_BACKEND=local 但 LOCAL_UNLIMITED_OCR_BASE_URL 为空。"
                "自托管 Unlimited-OCR 2 需要一台 NVIDIA 显卡服务器，详见 docs/local-unlimited-ocr.html。"
            ),
            "lang": "auto",
            "long_document": True,
            "location": "off",
        }
    return {
        "available": True,
        "engine": ENGINE,
        "label": "本地 Unlimited-OCR 2",
        "hint": (
            "团队自托管模型，公式转 LaTeX、表格转 Markdown、跨页合并都在；"
            "免费且原件不出内网，代价是需要一台 GPU 服务器跑模型。"
        ),
        "lang": "auto",
        "long_document": True,
        "location": "local",
    }


def _auth(settings: Settings) -> dict[str, Any] | None:
    key = (settings.local_unlimited_ocr_api_key or "").strip()
    if not key:
        return None
    return (settings.local_unlimited_ocr_user or "admin", key)


def _client(settings: Settings, timeout: float) -> httpx.Client:
    # 本地服务在内网/本机，按 egress 约定关掉代理，避免把请求错投到代理。
    auth = _auth(settings)
    return httpx.Client(
        timeout=timeout,
        transport=_transport,
        auth=auth,
        trust_env=False if _transport is None else True,
    )


def _throttle() -> None:
    global _last_request_at
    if _poll_override is not None:
        return
    with _throttle_lock:
        now = time.monotonic()
        wait = MIN_REQUEST_INTERVAL - (now - _last_request_at)
        if wait > 0:
            time.sleep(wait)
        _last_request_at = time.monotonic()


def _page_range_from_filter(page_filter: list[int] | None) -> str:
    """我们的 page_filter 是 0 索引；webui 要 1 索引、逗号/短横格式（如 1-5,8）。"""
    if not page_filter:
        return ""
    one_indexed = sorted({index + 1 for index in page_filter})
    return ",".join(str(n) for n in one_indexed)


def _submit(
    path: Path,
    data: bytes,
    settings: Settings,
    page_filter: list[int] | None,
) -> str:
    base = settings.local_unlimited_ocr_base_url.rstrip("/")
    _throttle()
    try:
        with _client(settings, settings.local_unlimited_ocr_timeout_seconds) as client:
            response = client.post(
                f"{base}/api/jobs",
                files={"files": (path.name, data, "application/pdf")},
                data={
                    "mode": "gundam",
                    "dpi": 200,
                    "tokens_per_page": 8000,
                    "page_range": _page_range_from_filter(page_filter),
                },
            )
    except httpx.HTTPError as exc:
        raise UnlimitedOcrError(f"提交本地识别任务失败：{exc}") from exc
    if response.status_code >= 400:
        raise UnlimitedOcrError(f"提交本地识别任务失败：HTTP {response.status_code} {response.text[:200]}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise UnlimitedOcrError("本地识别接口返回了非 JSON 内容") from exc
    job_id = payload.get("id")
    if not job_id:
        raise UnlimitedOcrError(f"提交本地识别任务没有返回 id：{payload!r}")
    return str(job_id)


def _poll(job_id: str, settings: Settings) -> dict[str, Any]:
    """轮询到终态。本地 GPU 比云端慢，给足超时；超时保留 job_id 不重提。"""
    base = settings.local_unlimited_ocr_base_url.rstrip("/")
    interval = _poll_override if _poll_override is not None else settings.local_unlimited_ocr_poll_seconds
    deadline = time.monotonic() + settings.local_unlimited_ocr_max_wait_seconds
    while True:
        _throttle()
        try:
            with _client(settings, settings.local_unlimited_ocr_timeout_seconds) as client:
                response = client.get(f"{base}/api/jobs/{job_id}")
        except httpx.HTTPError as exc:
            raise UnlimitedOcrError(f"查询本地识别结果失败：{exc}") from exc
        if response.status_code >= 400:
            raise UnlimitedOcrError(f"查询本地识别结果失败：HTTP {response.status_code}")
        try:
            snapshot = response.json()
        except ValueError as exc:
            raise UnlimitedOcrError("本地识别接口返回了非 JSON 内容") from exc
        status = str(snapshot.get("status") or "").strip()
        if status == "completed":
            return snapshot
        if status in ("failed", "cancelled"):
            reason = snapshot.get("error") or f"任务{status}"
            raise UnlimitedOcrError(f"本地解析失败：{reason}")
        if time.monotonic() >= deadline:
            raise UnlimitedOcrError(
                f"本地解析超时（job_id={job_id}，状态 {status or '未知'}）。"
                "结果不会丢，可稍后用该 job_id 继续查询。"
            )
        time.sleep(max(0.2, interval))


def _page_markdown(job_id: str, number: int, settings: Settings) -> str:
    base = settings.local_unlimited_ocr_base_url.rstrip("/")
    try:
        with _client(settings, settings.local_unlimited_ocr_timeout_seconds) as client:
            response = client.get(f"{base}/api/jobs/{job_id}/page-result/{number}")
    except httpx.HTTPError as exc:
        raise UnlimitedOcrError(f"获取第 {number} 页结果失败：{exc}") from exc
    if response.status_code == 404:
        return ""  # 超出实际页数
    if response.status_code >= 400:
        raise UnlimitedOcrError(f"获取第 {number} 页结果失败：HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise UnlimitedOcrError("本地识别接口返回了非 JSON 内容") from exc
    return str(payload.get("markdown") or "").strip()


_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")


def _blocks_from_markdown(markdown: str, page_num: int) -> list[OcrBlock]:
    """把一页 Markdown 拆成 title/text 块，给下游切分器标题边界与正文。

    本地模型返回的是已经结构化的 Markdown（带 # 标题层级、表格、LaTeX）。
    标题行 -> title 块（level 对应 # 数）；其余按段落聚成 text 块。
    """
    blocks: list[OcrBlock] = []
    order = 0
    current: list[str] = []
    for raw_line in markdown.splitlines():
        match = _HEADING_RE.match(raw_line.strip())
        if match:
            if current:
                order += 1
                blocks.append(
                    OcrBlock(kind="text", text="\n".join(current).strip(), order=order,
                             start_page=page_num, end_page=page_num)
                )
                current = []
            order += 1
            blocks.append(
                OcrBlock(
                    kind="title",
                    text=match.group(2).strip(),
                    level=len(match.group(1)),
                    start_page=page_num,
                    end_page=page_num,
                    order=order,
                )
            )
        else:
            current.append(raw_line.rstrip())
    if current:
        order += 1
        blocks.append(
            OcrBlock(kind="text", text="\n".join(current).strip(), order=order,
                     start_page=page_num, end_page=page_num)
        )
    return blocks


def _pages_from_snapshot(
    snapshot: dict[str, Any], job_id: str, settings: Settings, page_filter: list[int] | None
) -> list[OcrPage]:
    """从完成的任务里取每一页的 Markdown，组装成 OcrPage。

    优先用 snapshot 里的 pages 列表长度定页数；拿不到就按 page_filter 取，
    再不行从 1 顺序取到 404（上限保护）。
    """
    page_count = len(snapshot.get("pages") or [])
    if page_filter:
        numbers = [index + 1 for index in page_filter]
    elif page_count:
        numbers = list(range(1, page_count + 1))
    else:
        numbers = []
        for n in range(1, 400):  # 兜底：webui 单任务上限本就是 300 页
            if _page_markdown(job_id, n, settings):
                numbers.append(n)
            else:
                break

    pages: list[OcrPage] = []
    for number in numbers:
        markdown = _page_markdown(job_id, number, settings)
        if not markdown:
            continue
        blocks = _blocks_from_markdown(markdown, number)
        if not blocks:
            continue
        pages.append(OcrPage(page_num=number, blocks=blocks))
    return pages


def _cache_path(cache_dir: Path | None, digest: str, page_filter: list[int] | None) -> Path | None:
    if cache_dir is None:
        return None
    suffix = "all" if not page_filter else hashlib.sha256(
        json.dumps(sorted(page_filter)).encode()
    ).hexdigest()[:12]
    return cache_dir / "local-unlimited" / f"{digest[:32]}-{suffix}.json"


def _serialize(document: DocumentResult) -> dict[str, Any]:
    return {
        "engine": document.engine,
        "model": document.model,
        "page_count": document.page_count,
        "task_id": document.task_id,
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


def _deserialize(payload: dict[str, Any], task_id: str | None) -> DocumentResult:
    pages = [
        OcrPage(
            page_num=int(raw_page.get("page_num") or 1),
            blocks=[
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
            ],
        )
        for raw_page in payload.get("pages") or []
    ]
    return DocumentResult(
        pages=pages,
        page_count=int(payload.get("page_count") or len(pages)),
        cached=True,
        engine=str(payload.get("engine") or ENGINE),
        model=str(payload.get("model") or MODEL_LABEL),
        task_id=task_id,
    )


def parse_file(
    path: Path,
    settings: Settings,
    *,
    page_filter: list[int] | None = None,
    cache_dir: Path | None = None,
    file_name: str | None = None,
) -> DocumentResult:
    """解析一份文件（自托管本地后端实现）。

    和云端同一套模型，只是推理在团队内网的 GPU 服务器上完成。
    """
    if not available(settings):
        raise UnlimitedOcrError(
            "未配置本地识别服务，请设置 LOCAL_UNLIMITED_OCR_BASE_URL"
            "（并确认 UNLIMITED_OCR_BACKEND=local）。"
        )

    data = path.read_bytes()
    if not data:
        raise UnlimitedOcrError(f"{path.name} 是空文件")
    digest = hashlib.sha256(data).hexdigest()

    cache_file = _cache_path(cache_dir, digest, page_filter)
    if cache_file is not None and cache_file.exists():
        try:
            cached = _deserialize(json.loads(cache_file.read_text(encoding="utf-8")), None)
            logger.info("复用本地识别缓存：%s（%d 页）", path.name, cached.page_count)
            return cached
        except (ValueError, KeyError, TypeError) as exc:
            logger.warning("本地识别缓存损坏，重新解析：%s", exc)
            cache_file.unlink(missing_ok=True)

    job_id = _submit(path, data, settings, page_filter)
    snapshot = _poll(job_id, settings)
    pages = _pages_from_snapshot(snapshot, job_id, settings, page_filter)
    if not pages:
        raise UnlimitedOcrError("本地解析结果为空，可能这份文件没有可识别的文字")

    document = DocumentResult(
        pages=pages,
        page_count=len(pages),
        task_id=job_id,
        engine=ENGINE,
        model=MODEL_LABEL,
    )

    if cache_file is not None:
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(
                json.dumps(_serialize(document), ensure_ascii=False), encoding="utf-8"
            )
        except OSError as exc:
            logger.warning("写入本地识别缓存失败：%s", exc)

    logger.info("本地识别完成：%s，%d 页", path.name, document.page_count)
    return document
