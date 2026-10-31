from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models import Job, SourceFeed, utcnow
from app.services import sources

EDUCATION_ATTRIBUTES = {
    "province": "江苏",
    "grade": "初二",
    "subject": "数学",
    "publisher": "江苏凤凰教育出版社",
    "edition": "2025 版",
    "semester": "上册",
}

CHAPTER_ONE = """# 第一章 有理数

有理数包括正数、负数和零。数轴上的每一个点都对应一个有理数，这是初中数学建立数感的起点。

## 相反数与绝对值

只有符号不同的两个数互为相反数。绝对值表示数轴上一个点到原点的距离，永远不是负数。
"""

CHAPTER_TWO = """# 第二章 整式的加减

整式由单项式和多项式组成。合并同类项时只把系数相加，字母和字母的指数保持不变。

## 去括号

括号前是负号时，去掉括号后括号里每一项都要变号，这是最容易丢分的一步。
"""


def feed_payload(location: Path, **overrides) -> dict:
    payload = {
        "name": "共享盘教材",
        "kind": "folder",
        "location": str(location),
        "scope_type": "chain",
        "industry_code": "education",
        "chain_code": "basic-content",
        "enterprise_id": "demo-education",
        "purpose": "education_tutoring",
        "attributes": dict(EDUCATION_ATTRIBUTES),
        "interval_hours": 24,
        "enabled": True,
    }
    payload.update(overrides)
    return payload


def create_feed(client: TestClient, location: Path, **overrides) -> dict:
    response = client.post("/api/v1/sources", json=feed_payload(location, **overrides))
    assert response.status_code == 201, response.text
    return response.json()


def make_corpus(tmp_path: Path) -> Path:
    root = tmp_path / "教材同步目录"
    root.mkdir()
    (root / "第一章.md").write_text(CHAPTER_ONE, encoding="utf-8")
    (root / "第二章.md").write_text(CHAPTER_TWO, encoding="utf-8")
    return root


def sync(client: TestClient, feed_id: str) -> dict:
    response = client.post(f"/api/v1/sources/{feed_id}/sync")
    assert response.status_code == 202, response.text
    runs = client.get(f"/api/v1/sources/{feed_id}/runs").json()
    assert runs, "同步之后应该有记录"
    return runs[0]


def test_scan_folder_skips_hidden_unsupported_and_empty(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    (root / "第一章.md").write_text(CHAPTER_ONE, encoding="utf-8")
    (root / "程序.exe").write_text("x", encoding="utf-8")
    (root / "空文件.md").write_text("", encoding="utf-8")
    (root / ".隐藏.md").write_text("# 隐藏", encoding="utf-8")
    hidden_dir = root / ".git"
    hidden_dir.mkdir()
    (hidden_dir / "config.md").write_text("# 配置", encoding="utf-8")

    result = sources.scan_folder(root, max_bytes=10 * 1024 * 1024)

    assert [item.relative_path for item in result.files] == ["第一章.md"]
    reasons = {item["path"]: item["reason"] for item in result.skipped}
    assert "不支持" in reasons["程序.exe"]
    assert reasons["空文件.md"] == "空文件"
    # 隐藏目录整个跳过，不该出现在"跳过原因"里刷屏。
    assert ".隐藏.md" not in reasons


def test_scan_folder_reports_missing_directory(tmp_path):
    with pytest.raises(sources.SourceError):
        sources.scan_folder(tmp_path / "不存在", max_bytes=1024)


def test_parse_url_listing_accepts_tabs_and_bare_urls():
    text = (
        "# 供应商给的资源清单\n"
        "\n"
        "课件 A.pdf\thttps://example.com/files/a.pdf\n"
        "https://example.com/files/b.md\n"
    )
    assert sources.parse_url_listing(text) == [
        ("课件 A.pdf", "https://example.com/files/a.pdf"),
        ("b.md", "https://example.com/files/b.md"),
    ]


def test_parse_url_listing_decodes_encoded_filenames():
    """地址里的中文是百分号编码的，文件名不能保留成一串 %E5%8B%BE。"""
    entries = sources.parse_url_listing(
        "https://example.com/files/%E5%8B%BE%E8%82%A1%E5%AE%9A%E7%90%86.md\n"
    )
    assert entries == [
        ("勾股定理.md", "https://example.com/files/%E5%8B%BE%E8%82%A1%E5%AE%9A%E7%90%86.md")
    ]


def test_parse_url_listing_rejects_duplicate_names():
    with pytest.raises(sources.SourceError):
        sources.parse_url_listing(
            "a.md\thttps://example.com/a.md\n"
            "a.md\thttps://example.com/b.md\n"
        )


def test_first_sync_builds_incremental_batch_and_processes(client, tmp_path):
    root = make_corpus(tmp_path)
    feed = create_feed(client, root)

    run = sync(client, feed["id"])

    assert run["status"] == "succeeded"
    assert run["added"] == 2
    assert run["modified"] == 0
    assert run["batch_id"], "有变化就应该建增量批次"

    detail = client.get(f"/api/v1/batches/{run['batch_id']}").json()
    assert detail["total_assets"] == 2
    assert detail["total_units"] > 0
    # 批次能追溯回数据源，否则人看到一批陌生资料不知道从哪冒出来的。
    assert detail["source_feed_id"] == feed["id"]
    assert detail["source_feed_name"] == "共享盘教材"
    # 归属模板必须继承下来，否则处理时匹配不到模板、交付时也分不了类。
    assert detail["attributes"]["subject"] == "数学"
    assert detail["purpose"] == "education_tutoring"


def test_second_sync_without_changes_creates_no_batch(client, tmp_path):
    root = make_corpus(tmp_path)
    feed = create_feed(client, root)
    sync(client, feed["id"])

    run = sync(client, feed["id"])

    assert run["added"] == 0
    assert run["unchanged"] == 2
    assert run["batch_id"] is None
    assert "没有变化" in run["message"]


def test_modified_file_produces_new_incremental_batch(client, tmp_path):
    root = make_corpus(tmp_path)
    feed = create_feed(client, root)
    sync(client, feed["id"])

    target = root / "第一章.md"
    target.write_text(CHAPTER_ONE + "\n\n## 补充说明\n\n数轴三要素是原点、正方向、单位长度。\n", encoding="utf-8")
    run = sync(client, feed["id"])

    assert run["added"] == 0
    assert run["modified"] == 1
    assert run["unchanged"] == 1
    assert run["batch_id"]
    detail = client.get(f"/api/v1/batches/{run['batch_id']}").json()
    # 增量批次只带变化的文件，不是把整个目录重新处理一遍。
    assert detail["total_assets"] == 1


def test_removed_file_marks_missing_but_keeps_knowledge(client, tmp_path):
    root = make_corpus(tmp_path)
    feed = create_feed(client, root)
    first = sync(client, feed["id"])
    batch_id = first["batch_id"]
    before = client.get(f"/api/v1/batches/{batch_id}").json()["total_units"]

    (root / "第二章.md").unlink()
    run = sync(client, feed["id"])

    assert run["removed"] == 1
    assert run["batch_id"] is None
    assert "源里消失" in run["message"]
    # 源里消失不等于知识该消失：旧内容可能已经被 Agent 引用，删不删由人决定。
    assert client.get(f"/api/v1/batches/{batch_id}").json()["total_units"] == before

    listed = client.get("/api/v1/sources").json()[0]
    assert listed["missing_count"] == 1
    assert listed["file_count"] == 1


def test_scheduler_enqueues_due_feed_only_once(app, client, tmp_path):
    root = make_corpus(tmp_path)
    feed = create_feed(client, root)
    factory = app.state.session_factory
    with factory() as session:
        record = session.get(SourceFeed, feed["id"])
        record.next_sync_at = utcnow() - timedelta(minutes=1)
        session.commit()

    scheduler = sources.SourceScheduler(factory, app.state.settings, tick_seconds=5)
    assert scheduler.tick() == 1
    # 第二次不该再排一个：到期时间已推后，且已有排队中的任务。
    assert scheduler.tick() == 0

    with factory() as session:
        jobs = list(session.scalars(select(Job).where(Job.kind == sources.KIND_SYNC_SOURCE)))
        assert len(jobs) == 1
        assert jobs[0].payload_json["feed_id"] == feed["id"]
        record = session.get(SourceFeed, feed["id"])
        # SQLite 取回来的时间没有时区，比较前要归一，否则 naive 与 aware 不能比。
        next_sync = record.next_sync_at.replace(tzinfo=None)
        assert next_sync > utcnow().replace(tzinfo=None)


def test_disabled_feed_is_not_scheduled(app, client, tmp_path):
    root = make_corpus(tmp_path)
    feed = create_feed(client, root, enabled=False)
    factory = app.state.session_factory
    with factory() as session:
        record = session.get(SourceFeed, feed["id"])
        record.next_sync_at = utcnow() - timedelta(minutes=1)
        session.commit()

    scheduler = sources.SourceScheduler(factory, app.state.settings, tick_seconds=5)
    assert scheduler.tick() == 0


def test_preview_reports_unreachable_location(client, tmp_path):
    response = client.post(
        "/api/v1/sources/preview",
        json=feed_payload(tmp_path / "不存在" / "目录"),
    )

    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is False
    assert "不存在" in data["message"]


def test_preview_lists_files_before_saving(client, tmp_path):
    root = make_corpus(tmp_path)

    response = client.post("/api/v1/sources/preview", json=feed_payload(root))

    data = response.json()
    assert data["ok"] is True
    assert data["total"] == 2
    assert {item["path"] for item in data["files"]} == {"第一章.md", "第二章.md"}
    # 试扫不能落库：预览完还没建数据源。
    assert client.get("/api/v1/sources").json() == []


def test_source_is_scoped_to_workspace(client, tenant_factory, tmp_path):
    root = make_corpus(tmp_path)
    feed = create_feed(client, root)
    other = tenant_factory(workspace_name="别的工作区", email="other@example.com")

    assert other.get(f"/api/v1/sources/{feed['id']}/runs").status_code == 404
    assert other.post(f"/api/v1/sources/{feed['id']}/sync").status_code == 404
    assert other.delete(f"/api/v1/sources/{feed['id']}").status_code == 404


def test_deleting_source_keeps_batches_and_units(client, tmp_path):
    root = make_corpus(tmp_path)
    feed = create_feed(client, root)
    run = sync(client, feed["id"])
    batch_id = run["batch_id"]
    units = client.get(f"/api/v1/batches/{batch_id}").json()["total_units"]

    assert client.delete(f"/api/v1/sources/{feed['id']}").status_code == 204

    detail = client.get(f"/api/v1/batches/{batch_id}").json()
    assert detail["source_feed_id"] is None
    assert detail["total_units"] == units
    assert client.get("/api/v1/sources").json() == []


def test_sync_rejects_unknown_feed(client):
    assert client.post("/api/v1/sources/not-a-feed/sync").status_code == 404


def test_removed_file_is_reported_once(client, tmp_path):
    """消失只在第一次上报：否则数据源会永远显示"有变化"，人就不看了。"""
    root = make_corpus(tmp_path)
    feed = create_feed(client, root)
    sync(client, feed["id"])
    (root / "第二章.md").unlink()

    first = sync(client, feed["id"])
    second = sync(client, feed["id"])

    assert first["removed"] == 1
    assert second["removed"] == 0
    assert second["batch_id"] is None
    assert "没有变化" in second["message"]


def test_restored_file_returns_to_active_without_reprocessing(client, tmp_path):
    root = make_corpus(tmp_path)
    feed = create_feed(client, root)
    sync(client, feed["id"])
    content = (root / "第二章.md").read_text(encoding="utf-8")
    (root / "第二章.md").unlink()
    sync(client, feed["id"])

    (root / "第二章.md").write_text(content, encoding="utf-8")
    run = sync(client, feed["id"])

    # 文件回来了但内容一样：只需要把状态改回 active，没必要再处理一遍。
    assert run["added"] == 0
    assert run["modified"] == 0
    assert run["batch_id"] is None
    assert client.get("/api/v1/sources").json()[0]["missing_count"] == 0
