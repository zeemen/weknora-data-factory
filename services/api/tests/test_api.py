from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import KnowledgeUnit

EDUCATION_ATTRIBUTES = {
    "province": "江苏",
    "grade": "初二",
    "subject": "数学",
    "publisher": "江苏凤凰教育出版社",
    "edition": "2025 版",
    "semester": "上册",
}

SAMPLE_MARKDOWN = """# 勾股定理

勾股定理是初中数学的重要知识点。直角三角形两条直角边的平方和等于斜边的平方。

## 典型例题

已知直角三角形的两条直角边分别为 3 和 4，求斜边长度。根据勾股定理，斜边为 5。

## 易错点

计算时需要注意先确认哪一条边是斜边，避免把直角边和斜边混淆。本例题的适用条件要结合当前教材版本核对。
"""


def create_batch(client, *, attributes=None, purpose="education_tutoring"):
    response = client.post(
        "/api/v1/batches",
        json={
            "name": "八年级数学测试资料",
            "scope_type": "chain",
            "industry_code": "education",
            "chain_code": "basic-content",
            "enterprise_id": "demo-education",
            "purpose": purpose,
            "attributes": attributes if attributes is not None else EDUCATION_ATTRIBUTES,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def upload(client, batch_id, content=SAMPLE_MARKDOWN, filename="勾股定理.md"):
    response = client.post(
        f"/api/v1/batches/{batch_id}/assets",
        files=[("files", (filename, content.encode("utf-8"), "text/markdown"))],
    )
    assert response.status_code == 200, response.text
    return response.json()


def process(client, batch_id):
    response = client.post(f"/api/v1/batches/{batch_id}/process")
    assert response.status_code == 202, response.text
    return response.json()


def test_health(client):
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_options_include_education_and_tourism_dimensions(client):
    response = client.get("/api/v1/meta/options")
    assert response.status_code == 200
    data = response.json()
    assert {scope["value"] for scope in data["scopes"]} == {"industry", "chain", "enterprise"}
    education_keys = {item["key"] for item in data["attribute_fields"]["education_tutoring"]}
    assert {"province", "grade", "subject", "publisher", "edition"}.issubset(education_keys)
    tourism_keys = {item["key"] for item in data["attribute_fields"]["tourism_guide"]}
    assert {"venue_type", "venue_name", "region"}.issubset(tourism_keys)


def test_end_to_end_process_and_mock_delivery(client):
    batch = create_batch(client)
    uploaded = upload(client, batch["id"])
    assert len(uploaded["accepted"]) == 1
    process(client, batch["id"])

    detail = client.get(f"/api/v1/batches/{batch['id']}").json()
    assert detail["status"] == "ready"
    assert detail["total_units"] >= 3
    assert detail["total_assets"] == 1
    assert detail["units"][0]["source_locator"]
    assert detail["open_issues"] == 0

    delivery = client.post(
        f"/api/v1/batches/{batch['id']}/deliveries",
        json={"kb_id": "kb-demo", "kb_name": "初中数学知识库"},
    )
    assert delivery.status_code == 201, delivery.text
    assert delivery.json()["status"] == "completed"
    assert delivery.json()["mode"] == "mock"

    final_detail = client.get(f"/api/v1/batches/{batch['id']}").json()
    assert final_detail["status"] == "delivered"
    assert final_detail["deliveries"][0]["target_kb_name"] == "初中数学知识库"


def test_markdown_headings_produce_named_units_in_reading_order(client):
    batch = create_batch(client)
    upload(client, batch["id"])
    process(client, batch["id"])

    detail = client.get(f"/api/v1/batches/{batch['id']}").json()
    assert [unit["title"] for unit in detail["units"]] == ["勾股定理", "典型例题", "易错点"]
    assert [unit["unit_type"] for unit in detail["units"]] == [
        "knowledge_point",
        "question",
        # 正文提到「例题」不代表它是题目，标题「易错点」优先。
        "knowledge_point",
    ]
    # 标题存在 title 里，正文不能重复标题行，否则交付到知识库会出现两遍标题。
    assert all(not unit["content"].startswith("#") for unit in detail["units"])


def test_missing_classification_blocks_delivery(client):
    batch = create_batch(client, attributes={})
    upload(client, batch["id"])
    process(client, batch["id"])

    detail = client.get(f"/api/v1/batches/{batch['id']}").json()
    assert detail["status"] == "pending_review"
    assert detail["open_issues"] >= 5
    assert all(issue["code"] == "missing_classification" for issue in detail["issues"])

    blocked = client.post(
        f"/api/v1/batches/{batch['id']}/deliveries",
        json={"kb_id": "kb-demo", "kb_name": "测试库"},
    )
    assert blocked.status_code == 409


def test_confirming_all_issues_makes_batch_deliverable(client):
    """补不齐分类属性时，逐项确认后批次要自动转为可交付，否则用户会卡在死路。"""
    batch = create_batch(client, attributes={})
    upload(client, batch["id"])
    process(client, batch["id"])

    detail = client.get(f"/api/v1/batches/{batch['id']}").json()
    assert detail["status"] == "pending_review"
    for issue in detail["issues"]:
        response = client.patch(f"/api/v1/issues/{issue['id']}", json={"status": "resolved"})
        assert response.status_code == 200, response.text

    resolved = client.get(f"/api/v1/batches/{batch['id']}").json()
    assert resolved["status"] == "ready"
    assert resolved["open_issues"] == 0

    delivery = client.post(
        f"/api/v1/batches/{batch['id']}/deliveries",
        json={"kb_id": "kb-demo", "kb_name": "测试库"},
    )
    assert delivery.status_code == 201, delivery.text


def test_duplicate_upload_is_reported(client):
    batch = create_batch(client)
    content = SAMPLE_MARKDOWN.encode("utf-8")
    response = client.post(
        f"/api/v1/batches/{batch['id']}/assets",
        files=[
            ("files", ("a.md", content, "text/markdown")),
            ("files", ("b.md", content, "text/markdown")),
        ],
    )
    assert response.status_code == 200, response.text
    assert len(response.json()["accepted"]) == 1
    assert response.json()["duplicates"] == ["b.md"]


def test_tourism_builds_evidence_backed_topic_relations(client):
    attributes = {
        "venue_type": "博物馆",
        "venue_name": "南京博物院",
        "region": "南京",
        "culture_theme": "六朝文化",
    }
    batch = create_batch(client, attributes=attributes, purpose="tourism_guide")
    content = """# 青瓷莲花尊

这件青瓷莲花尊出土于南京，是六朝时期瓷器工艺的代表，体现了佛教艺术与江南文化的融合。

# 竹林七贤砖画

砖画表现魏晋时期人物风貌，与六朝文化密切相关，是南京博物院的重要藏品。
"""
    upload(client, batch["id"], content=content, filename="六朝文物.md")
    process(client, batch["id"])

    detail = client.get(f"/api/v1/batches/{batch['id']}").json()
    assert detail["total_units"] >= 2
    types = {unit["title"]: unit["unit_type"] for unit in detail["units"]}
    # 展陈资料里“人物”“场景”常作描述词出现，不能据此把展品判定成人物单元。
    assert types["青瓷莲花尊"] == "artifact"
    assert types["竹林七贤砖画"] == "artifact"
    assert detail["relations"]
    relation = detail["relations"][0]
    assert relation["evidence_source"]
    assert relation["evidence_target"]
    # 证据必须是可直接引用的原句，不能带 Markdown 标题符号。
    assert not relation["evidence_source"].startswith("#")
    assert not relation["evidence_target"].startswith("#")
    assert relation["status"] == "suggested"


def test_unsupported_image_is_visible_as_quality_issue(client):
    batch = create_batch(client)
    response = client.post(
        f"/api/v1/batches/{batch['id']}/assets",
        files=[("files", ("板书.jpg", b"not-a-real-image", "image/jpeg"))],
    )
    assert response.status_code == 200, response.text
    process(client, batch["id"])
    detail = client.get(f"/api/v1/batches/{batch['id']}").json()
    assert detail["assets"][0]["status"] == "needs_attention"
    assert any(issue["severity"] == "error" for issue in detail["issues"])


def deliver(client, batch_id):
    response = client.post(
        f"/api/v1/batches/{batch_id}/deliveries",
        json={"kb_id": "kb-demo", "kb_name": "初中数学知识库"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def join_as(client, email: str, role: str):
    """邀请一个成员并登录，用来验证"谁能做什么"真的在接口层拦住了。"""
    from fastapi.testclient import TestClient

    invitation = client.post(
        "/api/v1/members/invitations", json={"email": email, "role": role}
    ).json()
    token = invitation["invite_path"].rsplit("/", 1)[-1]
    member = TestClient(client.app)
    accepted = member.post(
        f"/api/v1/invitations/{token}/accept",
        json={"password": "Passw0rd123", "name": f"{role} 成员"},
    )
    assert accepted.status_code == 201, accepted.text
    return member


def test_revoke_delivery_returns_batch_to_ready(client):
    batch = create_batch(client)
    upload(client, batch["id"])
    process(client, batch["id"])
    delivery = deliver(client, batch["id"])
    assert delivery["revoked_at"] is None

    response = client.post(
        f"/api/v1/deliveries/{delivery['id']}/revoke", json={"reason": "正文错字已改，需重新导入"}
    )

    assert response.status_code == 200, response.text
    revoked = response.json()
    assert revoked["revoked_at"] is not None
    assert revoked["revoked_by_name"] == "管理员"
    assert "正文错字已改" in revoked["revoke_message"]

    detail = client.get(f"/api/v1/batches/{batch['id']}").json()
    # 撤回之后内容还在，只是目标库里没有了：批次回到"可交付"，改完能再导一次。
    assert detail["status"] == "ready"
    assert detail["deliveries"][0]["revoked_at"] is not None


def test_revoke_twice_is_rejected(client):
    batch = create_batch(client)
    upload(client, batch["id"])
    process(client, batch["id"])
    delivery = deliver(client, batch["id"])
    first = client.post(f"/api/v1/deliveries/{delivery['id']}/revoke", json={})
    assert first.status_code == 200, first.text

    second = client.post(f"/api/v1/deliveries/{delivery['id']}/revoke", json={})

    assert second.status_code == 409


def test_editor_cannot_revoke_delivery(client):
    batch = create_batch(client)
    upload(client, batch["id"])
    process(client, batch["id"])
    delivery = deliver(client, batch["id"])
    editor = join_as(client, "editor@example.com", "editor")
    try:
        response = editor.post(f"/api/v1/deliveries/{delivery['id']}/revoke", json={})
    finally:
        editor.close()

    # 「谁加工、谁放行」在接口层分开：编辑能改内容，但撤不撤由有交付权限的人定。
    assert response.status_code == 403


def test_revoke_delivery_from_other_workspace_is_404(client, tenant_factory):
    batch = create_batch(client)
    upload(client, batch["id"])
    process(client, batch["id"])
    delivery = deliver(client, batch["id"])
    other = tenant_factory(workspace_name="别的工作区", email="revoke@example.com")

    response = other.post(f"/api/v1/deliveries/{delivery['id']}/revoke", json={})

    assert response.status_code == 404


def test_delivery_maps_units_to_external_ids(client):
    """交付后每个单元都要记上对应的 WeKnora 知识 ID，否则无法单条追溯/重导。

    此前 external_id 只停留在交付级，哪个单元对应哪份知识无从查起。
    """
    batch = create_batch(client)
    upload(client, batch["id"])
    process(client, batch["id"])
    delivery = deliver(client, batch["id"])

    # 默认上传 1 个资源，按 asset 聚合成 1 份文档。
    assert delivery["delivered_entries"] == 1

    engine = client.app.state.engine
    with Session(engine) as session:
        units = session.scalars(
            select(KnowledgeUnit).where(KnowledgeUnit.batch_id == batch["id"])
        ).all()
        assert units
        for unit in units:
            assert unit.weknora_knowledge_id, "单元缺少外部知识 ID 映射"
        # 同一 asset 覆盖的单元记同一个 knowledge_id。
        assert len({unit.weknora_knowledge_id for unit in units}) == 1
