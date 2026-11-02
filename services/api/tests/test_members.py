from __future__ import annotations

from fastapi.testclient import TestClient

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

计算时需要注意先确认哪一条边是斜边，避免把直角边和斜边混淆。本实例的适用条件要结合当前教材版本核对。
"""


def invite(client, email: str, role: str = "editor") -> dict:
    response = client.post(
        "/api/v1/members/invitations", json={"email": email, "role": role}
    )
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["invite_path"] and payload["status"] == "pending"
    return payload


def token_of(invitation: dict) -> str:
    """invite_path 是给前端的页面地址，接口用的是其中的令牌。"""
    return invitation["invite_path"].rsplit("/", 1)[-1]


def join(app, invitation: dict, *, password: str = "Passw0rd123", name: str = "新成员"):
    token = token_of(invitation)
    client = TestClient(app)
    response = client.post(
        f"/api/v1/invitations/{token}/accept", json={"password": password, "name": name}
    )
    assert response.status_code == 201, response.text
    return client, response.json()


def create_ready_batch(client, name: str = "八年级数学测试资料") -> dict:
    response = client.post(
        "/api/v1/batches",
        json={
            "name": name,
            "scope_type": "chain",
            "industry_code": "education",
            "chain_code": "basic-content",
            "enterprise_id": "demo-education",
            "purpose": "education_tutoring",
            "attributes": EDUCATION_ATTRIBUTES,
        },
    )
    assert response.status_code == 201, response.text
    batch = response.json()
    client.post(
        f"/api/v1/batches/{batch['id']}/assets",
        files=[("files", ("勾股定理.md", SAMPLE_MARKDOWN.encode("utf-8"), "text/markdown"))],
    )
    client.post(f"/api/v1/batches/{batch['id']}/process")
    detail = client.get(f"/api/v1/batches/{batch['id']}").json()
    assert detail["status"] == "ready", detail
    return detail


def test_owner_invites_and_invitee_joins(anonymous_client, client):
    invitation = invite(client, "teacher@example.com", "editor")

    preview = anonymous_client.get(f"/api/v1/invitations/{token_of(invitation)}")
    assert preview.status_code == 200, preview.text
    assert preview.json()["email"] == "teacher@example.com"
    assert preview.json()["role_label"] == "编辑"

    editor, account = join(anonymous_client.app, invitation, name="王老师")
    assert account["user"]["role"] == "editor"
    assert account["user"]["name"] == "王老师"
    assert set(account["permissions"]) == {"batch:write", "review"}

    members = client.get("/api/v1/members").json()
    assert {member["email"] for member in members} == {
        "admin@zhishi.local",
        "teacher@example.com",
    }
    editor.close()

    # 同一链接不能再用一次；接受后邀请从待接受列表消失。
    replay = anonymous_client.post(
        f"/api/v1/invitations/{token_of(invitation)}/accept",
        json={"password": "Passw0rd123"},
    )
    assert replay.status_code == 404
    assert client.get("/api/v1/members/invitations").json() == []


def test_invitation_can_be_revoked(anonymous_client, client):
    invitation = invite(client, "revoked@example.com", "viewer")
    listing = client.get("/api/v1/members/invitations").json()
    assert len(listing) == 1

    revoked = client.delete(f"/api/v1/members/invitations/{listing[0]['id']}")
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"

    preview = anonymous_client.get(f"/api/v1/invitations/{token_of(invitation)}")
    assert preview.status_code == 404


def test_inviting_existing_member_is_rejected(client):
    """已经在同一条产品线里的人不必再邀请；跨产品线是另一回事（见 test_tenancy）。"""
    response = client.post(
        "/api/v1/members/invitations",
        json={"email": "admin@zhishi.local", "role": "editor"},
    )
    assert response.status_code == 409
    assert "已经是本条产品线的成员" in response.json()["detail"]


def test_only_managers_can_invite(client):
    invitation = invite(client, "editor@example.com", "editor")
    editor, _ = join(client.app, invitation)
    try:
        response = editor.post(
            "/api/v1/members/invitations",
            json={"email": "someone@example.com", "role": "viewer"},
        )
        assert response.status_code == 403
        assert "编辑" in response.json()["detail"]
    finally:
        editor.close()


def test_editor_can_build_but_not_deliver(client):
    invitation = invite(client, "maker@example.com", "editor")
    editor, _ = join(client.app, invitation, name="小周")
    try:
        detail = create_ready_batch(editor)
        assert detail["created_by_name"] == "小周"

        blocked = editor.post(
            f"/api/v1/batches/{detail['id']}/deliveries", json={"kb_id": "kb-demo"}
        )
        assert blocked.status_code == 403
        assert "导入知识库" in blocked.json()["detail"]
    finally:
        editor.close()


def test_reviewer_can_deliver_but_not_build(client):
    detail = create_ready_batch(client)

    invitation = invite(client, "checker@example.com", "reviewer")
    reviewer, account = join(client.app, invitation, name="审核员")
    try:
        assert set(account["permissions"]) == {"review", "deliver"}

        blocked = reviewer.post(
            "/api/v1/batches",
            json={
                "name": "不该建出来的批次",
                "scope_type": "chain",
                "industry_code": "education",
                "chain_code": "basic-content",
                "enterprise_id": "demo-education",
                "purpose": "education_tutoring",
                "attributes": EDUCATION_ATTRIBUTES,
            },
        )
        assert blocked.status_code == 403

        delivered = reviewer.post(
            f"/api/v1/batches/{detail['id']}/deliveries", json={"kb_id": "kb-demo"}
        )
        assert delivered.status_code == 201, delivered.text
        assert delivered.json()["created_by_name"] == "审核员"
    finally:
        reviewer.close()


def test_viewer_is_read_only(client):
    invitation = invite(client, "reader@example.com", "viewer")
    viewer, account = join(client.app, invitation)
    try:
        assert account["permissions"] == []
        assert viewer.get("/api/v1/batches").status_code == 200
        assert viewer.get("/api/v1/members").status_code == 200
        assert (
            viewer.post(
                "/api/v1/batches",
                json={
                    "scope_type": "chain",
                    "industry_code": "education",
                    "chain_code": "basic-content",
                    "enterprise_id": "demo-education",
                    "purpose": "education_tutoring",
                    "attributes": EDUCATION_ATTRIBUTES,
                },
            ).status_code
            == 403
        )
    finally:
        viewer.close()


def test_last_owner_cannot_be_demoted_or_removed(client):
    members = client.get("/api/v1/members").json()
    owner = next(member for member in members if member["is_self"])

    demote = client.patch(f"/api/v1/members/{owner['id']}", json={"role": "viewer"})
    assert demote.status_code == 400
    assert "至少需要一位管理员" in demote.json()["detail"]

    remove = client.delete(f"/api/v1/members/{owner['id']}")
    assert remove.status_code == 400
    assert "不能移除自己" in remove.json()["detail"]


def test_removed_member_loses_access(client):
    invitation = invite(client, "leaver@example.com", "editor")
    leaver, account = join(client.app, invitation)
    try:
        assert leaver.get("/api/v1/auth/me").status_code == 200

        removed = client.delete(f"/api/v1/members/{account['user']['id']}")
        assert removed.status_code == 200
        assert removed.json()["is_active"] is False

        assert leaver.get("/api/v1/auth/me").status_code == 401
        login = leaver.post(
            "/api/v1/auth/login",
            json={"email": "leaver@example.com", "password": "Passw0rd123"},
        )
        assert login.status_code == 401
        assert "停用" in login.json()["detail"]
    finally:
        leaver.close()


def test_issue_resolution_records_reviewer(client):
    response = client.post(
        "/api/v1/batches",
        json={
            "name": "缺分类的批次",
            "scope_type": "chain",
            "industry_code": "education",
            "chain_code": "basic-content",
            "enterprise_id": "demo-education",
            "purpose": "education_tutoring",
            "attributes": {},
        },
    )
    batch = response.json()
    client.post(
        f"/api/v1/batches/{batch['id']}/assets",
        files=[("files", ("勾股定理.md", SAMPLE_MARKDOWN.encode("utf-8"), "text/markdown"))],
    )
    client.post(f"/api/v1/batches/{batch['id']}/process")

    detail = client.get(f"/api/v1/batches/{batch['id']}").json()
    issue = next(item for item in detail["issues"] if item["code"] == "missing_classification")

    resolved = client.patch(f"/api/v1/issues/{issue['id']}", json={"status": "resolved"})
    assert resolved.status_code == 200
    assert resolved.json()["resolved_by_name"] == "管理员"
    assert resolved.json()["resolved_at"] is not None

    reopened = client.patch(f"/api/v1/issues/{issue['id']}", json={"status": "open"})
    assert reopened.json()["resolved_by_name"] is None
