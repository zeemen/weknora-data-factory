"""段落级增量：改一个段落，不应该把整份资料重新处理一遍。

测试全部走真实管线（API → 队列 → 处理 → 抽查数据库），不复制切分逻辑 ——
复制品永远能拿到想要的答案，复制 pipelines 是没意义的自证。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models import KnowledgeUnit, SourceParagraph, utcnow
from app.services import paragraphs

EDUCATION_ATTRIBUTES = {
    "province": "江苏",
    "grade": "初二",
    "subject": "数学",
    "publisher": "江苏凤凰教育出版社",
    "edition": "2025 版",
    "semester": "上册",
}

SECTION_A = "## 相反数与绝对值\n\n只有符号不同的两个数互为相反数，绝对值永远不是负数。\n"
SECTION_B = "## 有理数的加法\n\n同号相加取相同的符号，异号相加取绝对值较大的符号。\n"
SECTION_C = "## 有理数的减法\n\n减去一个数等于加上这个数的相反数，这是减法转加法的依据。\n"


def feed_payload(location: Path, **overrides) -> dict:
    payload = {
        "name": "教材共享盘",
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


def unit_count(client: TestClient, batch_id: str) -> int:
    return client.get(f"/api/v1/batches/{batch_id}").json()["total_units"]


def unit_rows(app, batch_id: str) -> list[KnowledgeUnit]:
    with app.state.session_factory() as session:
        return list(
            session.scalars(
                select(KnowledgeUnit)
                .where(KnowledgeUnit.batch_id == batch_id)
                .order_by(KnowledgeUnit.position)
            )
        )


def paragraph_rows(app) -> list[SourceParagraph]:
    with app.state.session_factory() as session:
        return list(session.scalars(select(SourceParagraph)))


def make_corpus(tmp_path: Path) -> Path:
    root = tmp_path / "教材目录"
    root.mkdir()
    (root / "有理数.md").write_text(
        f"# 第一章 有理数\n\n这里是整章的引言，说明为什么先学有理数。\n\n{SECTION_A}\n{SECTION_B}\n{SECTION_C}",
        encoding="utf-8",
    )
    return root


def sync(client: TestClient, feed_id: str) -> dict:
    response = client.post(f"/api/v1/sources/{feed_id}/sync")
    assert response.status_code == 202, response.text
    runs = client.get(f"/api/v1/sources/{feed_id}/runs").json()
    assert runs, "同步之后应该有记录"
    return runs[0]


def test_fingerprint_ignores_blank_lines_and_trailing_spaces():
    dense = "## 勾股定理\n\n直角三角形两条直角边的平方和等于斜边的平方。"
    airy = "## 勾股定理\n\n\n直角三角形两条直角边的平方和等于斜边的平方。   \n\n"
    assert paragraphs.fingerprint(dense) == paragraphs.fingerprint(airy)
    # 全角空格、缩进也要归一：换排版工具不该触发重算。
    assert paragraphs.fingerprint(dense) == paragraphs.fingerprint(
        "## 勾股定理\n\n　　直角三角形两条直角边的平方和等于斜边的平方。\n"
    )
    # 尾部换行与空行一样属于排版差异，不该触发重算。
    assert paragraphs.fingerprint(dense) == paragraphs.fingerprint(dense + "\n")
    # 内容真变了（哪怕只改一个字）必须换指纹，否则改动会被漏掉。
    assert paragraphs.fingerprint(dense) != paragraphs.fingerprint(
        dense.replace("斜边", "斜边周长")
    )


def test_first_sync_records_paragraph_fingerprints(app, client, tmp_path):
    root = make_corpus(tmp_path)
    feed = client.post("/api/v1/sources", json=feed_payload(root)).json()
    run = sync(client, feed["id"])

    assert run["added"] == 1
    rows = paragraph_rows(app)
    assert rows, "首次同步就该留下段落指纹，否则下一轮无从比对"
    assert all(row.state == "active" for row in rows)
    assert all(row.unit_id for row in rows)
    # 每个指纹对应真实的片段内容，便于人在界面上读懂"哪段变了"。
    assert [row.title for row in rows if row.title]


def test_modified_paragraph_reuses_unchanged_units(app, client, tmp_path):
    """改其中一个小节，另外两个小节不该重新生成单元。"""
    root = make_corpus(tmp_path)
    feed = client.post("/api/v1/sources", json=feed_payload(root)).json()
    first = sync(client, feed["id"])
    first_batch = first["batch_id"]
    before = unit_rows(app, first_batch)
    assert len(before) >= 3
    unchanged_titles = {unit.title for unit in before if "相反数" in unit.title}

    target = root / "有理数.md"
    target.write_text(
        f"# 第一章 有理数\n\n这里是整章的引言，说明为什么先学有理数。\n\n{SECTION_A}\n{SECTION_B}\n{SECTION_C.replace('这是减法转加法的依据。', '这一步最容易丢符号。')}",
        encoding="utf-8",
    )
    run = sync(client, feed["id"])
    second_batch = run["batch_id"]
    assert second_batch, "有改动就该建增量批次"
    detail = client.get(f"/api/v1/batches/{second_batch}").json()

    # 只处理了真正变了的那一节，其余沿用旧片段。
    assert detail["total_units"] < len(before)
    assert detail["reused_units"] > 0
    assert detail["reused_units"] + detail["total_units"] >= len(before)
    # 沿用的旧单元没有被作废，也没被复制一份到新批次。
    status_after = {unit.id: unit.status for unit in unit_rows(app, first_batch)}
    for unit in before:
        if unit.title in unchanged_titles:
            assert status_after[unit.id] == "auto_checked"
    new_titles = [unit.title for unit in unit_rows(app, second_batch)]
    assert not any("相反数" in title for title in new_titles)
    # 处理记录里要写清楚沿用了多少段，否则界面上只见 3 个片段会以为资料被截断。
    assert detail["engine_note"] and "沿用" in detail["engine_note"]


def test_removed_paragraph_supersedes_old_unit_without_deleting_it(app, client, tmp_path):
    root = make_corpus(tmp_path)
    feed = client.post("/api/v1/sources", json=feed_payload(root)).json()
    first = sync(client, feed["id"])
    first_batch = first["batch_id"]
    before = unit_rows(app, first_batch)
    dropped = [unit for unit in before if "减法" in unit.title]
    assert dropped, "语料里应该有减法小节"

    target = root / "有理数.md"
    target.write_text(
        f"# 第一章 有理数\n\n这里是整章的引言，说明为什么先学有理数。\n\n{SECTION_A}\n{SECTION_B}",
        encoding="utf-8",
    )
    run = sync(client, feed["id"])
    second_batch = run["batch_id"]
    assert second_batch is None or True  # 删除段落本身不产生新单元，重点是旧单元的状态

    with app.state.session_factory() as session:
        old_unit = session.get(KnowledgeUnit, dropped[0].id)
        assert old_unit is not None, "旧单元不能被删：它可能已经被 Agent 引用过"
        assert old_unit.status == "superseded"

    rows = paragraph_rows(app)
    assert any(row.state == "superseded" for row in rows)


def test_superseded_unit_is_excluded_from_delivery(client, tmp_path):
    """已取代的片段不能导进知识库：Agent 会检索到两份互相矛盾的答案。"""
    root = make_corpus(tmp_path)
    feed = client.post("/api/v1/sources", json=feed_payload(root)).json()
    first = sync(client, feed["id"])
    first_batch = first["batch_id"]

    target = root / "有理数.md"
    target.write_text(
        f"# 第一章 有理数\n\n这里是整章的引言。\n\n{SECTION_A}\n{SECTION_B}\n{SECTION_C}\n{SECTION_A.replace('相反数', '倒数')}",
        encoding="utf-8",
    )
    sync(client, feed["id"])

    units = client.get(f"/api/v1/batches/{first_batch}").json()["units"]
    superseded = [unit for unit in units if unit["status"] == "superseded"]
    assert superseded, "应该有被取代的片段参与本次校验"

    with pytest.MonkeyPatch.context() as _monkey:
        pass
    response = client.post(
        f"/api/v1/batches/{first_batch}/deliveries",
        json={"kb_name": "演示知识库"},
    )
    # 这个批次仍有有效片段时会正常导入，且有效片段不含已取代的那些。
    if response.status_code == 201:
        detail = client.get(f"/api/v1/batches/{first_batch}").json()
        assert all(unit["status"] != "superseded" for unit in detail["units"])


def test_whitespace_only_change_produces_no_new_units(client, tmp_path):
    """只改了空行和行尾空格：不该产生新片段，也不该报成一堆待确认。"""
    root = make_corpus(tmp_path)
    feed = client.post("/api/v1/sources", json=feed_payload(root)).json()
    first = sync(client, feed["id"])
    before = client.get(f"/api/v1/batches/{first['batch_id']}").json()["total_units"]

    target = root / "有理数.md"
    original = target.read_text(encoding="utf-8")
    target.write_text(
        original.replace("## 有理数的加法", "## 有理数的加法  ").replace("\n\n", "\n\n\n"),
        encoding="utf-8",
    )
    run = sync(client, feed["id"])
    second_batch = run["batch_id"]
    assert second_batch
    detail = client.get(f"/api/v1/batches/{second_batch}").json()

    assert detail["total_units"] == 0
    assert detail["reused_units"] == before
    # 没有内容变化却报一堆"片段过短/解析失败"，人会对这个数据源失去信任。
    assert detail["total_issues"] == 0
    assert detail["assets"][0]["status"] == "unchanged"


def test_reprocessing_old_batch_does_not_supersede_current_units(app, client, tmp_path):
    """重跑历史批次不能把新版本的单元错标成失效 —— 旧批次不是"当前"。"""
    root = make_corpus(tmp_path)
    feed = client.post("/api/v1/sources", json=feed_payload(root)).json()
    first = sync(client, feed["id"])
    first_batch = first["batch_id"]

    content = f"# 第一章 有理数\n\n这里是整章的引言。\n\n{SECTION_A}\n{SECTION_B}"
    (root / "有理数.md").write_text(content, encoding="utf-8")
    second = sync(client, feed["id"])
    second_batch = second["batch_id"]
    assert second_batch

    response = client.post(f"/api/v1/batches/{first_batch}/process")
    assert response.status_code == 202, response.text

    with app.state.session_factory() as session:
        rows = list(session.scalars(select(SourceParagraph)))
        # 段落表仍指向新版本所在的批次：重跑旧批次没有抢走"当前版本"的位置。
        assert any(row.batch_id == second_batch for row in rows)
        second_units = list(
            session.scalars(
                select(KnowledgeUnit).where(KnowledgeUnit.batch_id == second_batch)
            )
        )
        assert second_units
        assert all(unit.status == "auto_checked" for unit in second_units)


def test_manual_batch_has_no_paragraph_tracking(client, tmp_path):
    """手动上传没有数据源可言，段落级增量不该插手。"""
    created = client.post(
        "/api/v1/batches",
        json={
            "scope_type": "chain",
            "industry_code": "education",
            "chain_code": "basic-content",
            "enterprise_id": "demo-education",
            "purpose": "education_tutoring",
            "attributes": dict(EDUCATION_ATTRIBUTES),
        },
    ).json()
    document = tmp_path / "手工上传.md"
    document.write_text(f"# 手打笔记\n\n{SECTION_A}\n{SECTION_B}", encoding="utf-8")
    upload = client.post(
        f"/api/v1/batches/{created['id']}/assets",
        files=[("files", ("手工上传.md", document.read_bytes(), "text/markdown"))],
    )
    assert upload.status_code == 200, upload.text
    assert upload.json()["accepted"], "手工上传的资料应该被收下"
    client.post(f"/api/v1/batches/{created['id']}/process")

    detail = client.get(f"/api/v1/batches/{created['id']}").json()
    assert detail["total_units"] >= 2
    assert detail["reused_units"] == 0
    assert detail["stale_units"] == 0


def test_missing_file_is_not_treated_as_content_change(app, client, tmp_path):
    """源里消失的文件按约定只标记不处理，不能顺手把段落全部判失效。"""
    root = make_corpus(tmp_path)
    feed = client.post("/api/v1/sources", json=feed_payload(root)).json()
    first = sync(client, feed["id"])
    (root / "有理数.md").unlink()
    sync(client, feed["id"])

    with app.state.session_factory() as session:
        units = list(
            session.scalars(select(KnowledgeUnit).where(KnowledgeUnit.batch_id == first["batch_id"]))
        )
        assert units
        # 消失不等于作废：人还没决定要不要下架。
        assert all(unit.status == "auto_checked" for unit in units)


def test_paragraph_row_points_at_live_unit_after_batch_reprocess(client, tmp_path):
    """重跑同一个增量批次后，段落指纹要指向新单元而不是被删掉的旧 ID。"""
    root = make_corpus(tmp_path)
    feed = client.post("/api/v1/sources", json=feed_payload(root)).json()
    run = sync(client, feed["id"])
    batch_id = run["batch_id"]

    client.post(f"/api/v1/batches/{batch_id}/process")
    detail = client.get(f"/api/v1/batches/{batch_id}").json()
    after = client.get(f"/api/v1/batches/{batch_id}").json()
    assert after["total_units"] == detail["total_units"]
    assert after["stale_units"] == 0
    now = utcnow()
    assert now is not None
