"""云端 Unlimited-OCR 适配层的单元测试。

全部走 `httpx.MockTransport`，不联网、不消耗百度额度。
覆盖的关键行为：token 复用、异步轮询、跨页段落合并、表格 Markdown 优先、
页眉页脚丢弃、失败如实抛出、按内容哈希命中缓存、凭据缺失时不假装可用。
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.factory import create_app
from app.services import ocr, unlimited_ocr
from app.services.extraction import EmptyDocumentError, extract_sections


def page(num: int, layouts: list[dict], tables: list[dict] | None = None) -> dict:
    return {"page_num": num, "layouts": layouts, "tables": tables or []}


def layout(
    text: str,
    *,
    kind: str = "text",
    merge: str = "",
    sub_type: str = "",
    layout_id: str | None = None,
) -> dict:
    return {
        "layout_id": layout_id or f"layout-{abs(hash(text)) % 10**8}",
        "type": kind,
        "text": text,
        "merge_text": merge,
        "sub_type": sub_type,
    }


class FakeBaidu:
    """把百度的三个接口 + BOS 下载地址都演出来。"""

    def __init__(
        self,
        pages: list[dict],
        *,
        statuses: tuple[str, ...] = ("pending", "success"),
        markdown: str | None = None,
        with_parse_url: bool = True,
    ) -> None:
        self.pages = pages
        self.statuses = list(statuses)
        self.markdown = markdown
        self.with_parse_url = with_parse_url
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == unlimited_ocr.TOKEN_PATH:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 2_592_000})
        if path == unlimited_ocr.TASK_PATH:
            return httpx.Response(
                200,
                json={"error_code": 0, "error_msg": "", "result": {"task_id": "task-1"}},
            )
        if path == unlimited_ocr.QUERY_PATH:
            status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
            result: dict = {
                "task_id": "task-1",
                "status": status,
                "task_error": None,
                "cost_page_num": len(self.pages),
            }
            if status == "success":
                if self.with_parse_url:
                    result["parse_result_url"] = "https://files.example/result.json"
                if self.markdown is not None:
                    result["markdown_url"] = "https://files.example/result.md"
            if status == "failed":
                result["task_error"] = "额度不足"
            return httpx.Response(
                200, json={"error_code": 0, "error_msg": "success", "result": result}
            )
        if path == "/result.json":
            return httpx.Response(200, json={"file_name": "sample.pdf", "pages": self.pages})
        if path == "/result.md":
            return httpx.Response(200, text=self.markdown or "")
        return httpx.Response(404, text="unexpected path")

    @property
    def token_calls(self) -> int:
        return sum(1 for item in self.requests if item.url.path == unlimited_ocr.TOKEN_PATH)

    @property
    def query_calls(self) -> int:
        return sum(1 for item in self.requests if item.url.path == unlimited_ocr.QUERY_PATH)


@pytest.fixture(autouse=True)
def _reset_module():
    unlimited_ocr.reset()
    yield
    unlimited_ocr.reset()


@pytest.fixture
def cloud_settings(tmp_path: Path) -> Settings:
    return Settings(
        app_env="test",
        data_dir=tmp_path / "data",
        baidu_ocr_api_key="test-key",
        baidu_ocr_secret_key="test-secret",
        baidu_ocr_poll_seconds=0.0,
        baidu_ocr_max_wait_seconds=5.0,
    )


@pytest.fixture
def sample_file(tmp_path: Path) -> Path:
    path = tmp_path / "sample.pdf"
    path.write_bytes(b"%PDF-1.4 fake body for hashing")
    return path


def _install(server: FakeBaidu) -> None:
    unlimited_ocr.configure(transport=httpx.MockTransport(server.handler), poll_interval=0.0)


def test_token_fetched_once_and_task_polled(cloud_settings: Settings, sample_file: Path) -> None:
    server = FakeBaidu(
        [
            page(
                0,
                [
                    layout("勾股定理", kind="title", sub_type="title_1"),
                    layout("直角三角形两直角边的平方和等于斜边的平方。"),
                ],
            )
        ]
    )
    _install(server)

    document = unlimited_ocr.parse_file(sample_file, cloud_settings)

    assert len(document.pages) == 1
    markdown = document.pages[0].markdown()
    # 标题层级直接来自 sub_type，切分器认这个 # 号。
    assert markdown.startswith("# 勾股定理")
    assert "直角三角形两直角边的平方和等于斜边的平方。" in markdown
    # token 有效期 30 天，一次解析不该换两次。
    assert server.token_calls == 1
    # pending → success，查询了两次。
    assert server.query_calls == 2
    assert document.task_id == "task-1"


def test_cross_page_paragraph_is_merged(cloud_settings: Settings, sample_file: Path) -> None:
    server = FakeBaidu(
        [
            page(0, [layout("本章介绍", merge="begin")]),
            page(1, [layout("了勾股定理的历史与证明。", merge="end")]),
        ]
    )
    _install(server)

    document = unlimited_ocr.parse_file(sample_file, cloud_settings)

    # 合并后的段落归到起始页，后续页不再重复出现。
    assert [item.page_num for item in document.pages] == [1]
    blocks = document.pages[0].blocks
    assert len(blocks) == 1
    assert blocks[0].text == "本章介绍了勾股定理的历史与证明。"
    assert blocks[0].start_page == 1
    assert blocks[0].end_page == 2
    assert blocks[0].merged is True
    assert document.merged_blocks == 1


def test_table_markdown_wins_over_plain_text(cloud_settings: Settings, sample_file: Path) -> None:
    table_layout = layout("日期 区域 设备", kind="table", layout_id="layout-t1")
    server = FakeBaidu(
        [
            page(
                0,
                [table_layout],
                tables=[
                    {
                        "layout_id": "layout-t1",
                        "markdown": "| 日期 | 区域 |\n| --- | --- |\n| 10-08 | A 区 |",
                    }
                ],
            )
        ]
    )
    _install(server)

    document = unlimited_ocr.parse_file(sample_file, cloud_settings)

    markdown = document.pages[0].markdown()
    assert "| 日期 | 区域 |" in markdown
    # 拼成一行的纯文本会丢列结构，不能作为表格正文。
    assert "日期 区域 设备" not in markdown


def test_headers_footers_and_page_numbers_dropped(
    cloud_settings: Settings, sample_file: Path
) -> None:
    server = FakeBaidu(
        [
            page(
                0,
                [
                    layout("八年级数学·上册", kind="header"),
                    layout("二、勾股定理的证明", kind="title", sub_type="title_2"),
                    layout("赵爽弦图用四个全等直角三角形拼出正方形。"),
                    layout("12", kind="page_number"),
                    layout("版权所有", kind="footer"),
                ],
            )
        ]
    )
    _install(server)

    markdown = unlimited_ocr.parse_file(sample_file, cloud_settings).pages[0].markdown()

    assert "## 二、勾股定理的证明" in markdown
    assert "赵爽弦图" in markdown
    assert "八年级数学·上册" not in markdown
    assert "版权所有" not in markdown
    # 页码单独成段会把切分器带偏，必须在源头丢掉。
    assert "\n12\n" not in f"\n{markdown}\n"


def test_failed_task_raises_instead_of_returning_empty(
    cloud_settings: Settings, sample_file: Path
) -> None:
    server = FakeBaidu([page(0, [layout("正文")])], statuses=("failed",))
    _install(server)

    with pytest.raises(unlimited_ocr.UnlimitedOcrError) as excinfo:
        unlimited_ocr.parse_file(sample_file, cloud_settings)
    assert "额度不足" in str(excinfo.value)


def test_cache_hit_avoids_second_billing(cloud_settings: Settings, sample_file: Path) -> None:
    server = FakeBaidu([page(0, [layout("同一个内容不该付两次钱。")])])
    _install(server)

    first = unlimited_ocr.parse_file(
        sample_file, cloud_settings, cache_dir=cloud_settings.data_dir / "ocr-cache"
    )
    calls_after_first = len(server.requests)

    second = unlimited_ocr.parse_file(
        sample_file, cloud_settings, cache_dir=cloud_settings.data_dir / "ocr-cache"
    )

    assert first.cached is False
    assert second.cached is True
    assert second.pages[0].markdown() == first.pages[0].markdown()
    assert len(server.requests) == calls_after_first, "命中缓存后不该再发任何请求"


def test_page_filter_is_sent_as_zero_based_json(
    cloud_settings: Settings, sample_file: Path
) -> None:
    server = FakeBaidu([page(1, [layout("第二页正文。")])])
    _install(server)

    unlimited_ocr.parse_file(sample_file, cloud_settings, page_filter=[1, 3])

    submit = next(item for item in server.requests if item.url.path == unlimited_ocr.TASK_PATH)
    form = parse_qs(submit.content.decode())
    # 接口的页码从 0 开始，只送真正需要识别的页，避免为已有文字层的页重复付费。
    assert json.loads(form["page_filter"][0]) == [1, 3]
    assert form["file_name"][0] == "sample.pdf"
    assert form["angle_adjust"][0] == "true"


def test_markdown_only_result_degrades_honestly(
    cloud_settings: Settings, sample_file: Path
) -> None:
    server = FakeBaidu(
        [], with_parse_url=False, markdown="# 第一章\n\n只有整篇 Markdown，没有分页结构。"
    )
    _install(server)

    document = unlimited_ocr.parse_file(sample_file, cloud_settings)

    # 给不出页码就不编页码，交给上层用「全文」定位。
    assert document.pages == []
    assert document.whole_markdown is not None
    assert "只有整篇 Markdown" in document.whole_markdown


def test_missing_credentials_reports_unavailable(tmp_path: Path) -> None:
    empty = Settings(app_env="test", data_dir=tmp_path / "data")

    assert unlimited_ocr.available(empty) is False
    info = unlimited_ocr.describe(empty)
    assert info["available"] is False
    assert info["engine"] == "unlimited-ocr"
    assert "BAIDU_OCR_API_KEY" in info["hint"]


def test_credentials_present_reports_long_document(tmp_path: Path) -> None:
    configured = Settings(
        app_env="test",
        data_dir=tmp_path / "data",
        baidu_ocr_api_key="k",
        baidu_ocr_secret_key="s",
    )

    info = unlimited_ocr.describe(configured)

    assert info["available"] is True
    assert info["long_document"] is True
    assert "LaTeX" in info["hint"]


def test_parse_without_credentials_raises(tmp_path: Path, sample_file: Path) -> None:
    empty = Settings(app_env="test", data_dir=tmp_path / "data")

    with pytest.raises(unlimited_ocr.UnlimitedOcrError):
        unlimited_ocr.parse_file(sample_file, empty)


def _cloud_app(tmp_path: Path, **overrides) -> TestClient:
    settings = Settings(
        app_env="test",
        database_url=f"sqlite:///{tmp_path / 'cloud.db'}",
        data_dir=tmp_path / "data",
        weknora_mock_mode=True,
        weknora_default_kb_id="demo-kb",
        bootstrap_email="admin@zhishi.local",
        bootstrap_password="zhishi-2026",
        job_inline=True,
        **overrides,
    )
    return TestClient(create_app(settings))


def test_capabilities_reports_cloud_engine(tmp_path: Path) -> None:
    client = _cloud_app(
        tmp_path, baidu_ocr_api_key="k", baidu_ocr_secret_key="s", ocr_engine="auto"
    )
    with client:
        response = client.get("/api/v1/meta/capabilities")

    assert response.status_code == 200, response.text
    ocr_info = response.json()["ocr"]
    assert ocr_info["engine"] == "unlimited-ocr"
    assert ocr_info["long_document"] is True


def test_capabilities_respects_paddle_only_setting(tmp_path: Path) -> None:
    client = _cloud_app(
        tmp_path, baidu_ocr_api_key="k", baidu_ocr_secret_key="s", ocr_engine="paddle"
    )
    with client:
        response = client.get("/api/v1/meta/capabilities")

    ocr_info = response.json()["ocr"]
    # 明确指定只用本地时必须听配置的，不能"顺便"用上云端。
    assert ocr_info["engine"] == "paddleocr"
    assert ocr_info["long_document"] is False


def test_capabilities_unlimited_without_credentials_is_unavailable(tmp_path: Path) -> None:
    client = _cloud_app(tmp_path, ocr_engine="unlimited")
    with client:
        response = client.get("/api/v1/meta/capabilities")

    ocr_info = response.json()["ocr"]
    assert ocr_info["available"] is False
    assert ocr_info["label"] == "云端识别未配置"


def _blank_pdf(path: Path) -> Path:
    """没有文字层的 PDF —— 扫描件的本质。pypdf 能造出这种空白页。"""
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.write(path)
    return path


def test_scanned_pdf_routes_to_cloud(cloud_settings: Settings, tmp_path: Path) -> None:
    target = _blank_pdf(tmp_path / "scanned.pdf")
    server = FakeBaidu(
        [
            page(
                0,
                [
                    layout("第三节 勾股定理", kind="title", sub_type="title_1"),
                    layout("直角三角形两直角边的平方和等于斜边的平方。"),
                ],
            )
        ]
    )
    _install(server)

    sections = extract_sections(target, cloud_settings)

    assert len(sections) == 1
    section = sections[0]
    assert section.ocr is True
    assert section.ocr_engine == "unlimited-ocr"
    assert section.locator == "第 1 页（云端识别）"
    # 云端不给逐行置信度就不编分数，但单元置信度必须低于原生文字层。
    assert section.ocr_confidence is None
    assert section.confidence < 78
    # 标题层级保留成 #，切分器能直接用。
    assert section.text.startswith("# 第三节 勾股定理")


def test_image_prefers_cloud_over_local(cloud_settings: Settings, tmp_path: Path) -> None:
    """图片必须先走云端：公式与表格正是本地逐行引擎读不准的部分。"""
    target = tmp_path / "page.png"
    target.write_bytes(b"\x89PNG\r\n\x1a\nnot-a-real-image")
    _install(
        FakeBaidu(
            [
                page(
                    0,
                    [
                        layout("一、赵爽弦图", kind="title", sub_type="title_1"),
                        layout("四个全等直角三角形拼成一个正方形。"),
                    ],
                )
            ]
        )
    )

    sections = extract_sections(target, cloud_settings)

    assert len(sections) == 1
    assert sections[0].ocr_engine == "unlimited-ocr"
    assert sections[0].locator == "图片识别（云端识别）"
    assert sections[0].text.startswith("# 一、赵爽弦图")


def test_cloud_failure_reports_reason_instead_of_blaming_the_file(
    cloud_settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _blank_pdf(tmp_path / "scanned.pdf")
    _install(FakeBaidu([page(0, [layout("正文")])], statuses=("failed",)))
    # 模拟本机没有装 PaddleOCR：这时唯一的指望就是云端。
    monkeypatch.setattr(ocr, "available", lambda: False)

    with pytest.raises(EmptyDocumentError) as excinfo:
        extract_sections(target, cloud_settings)

    message = str(excinfo.value)
    assert "云端识别失败" in message
    assert "额度不足" in message
    # 不能笼统说「图片可能模糊」，否则用户会去重新扫描原件。
    assert "services/api[ocr]" in message
