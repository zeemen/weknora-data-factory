"""多 Agent 产品线场景：一个账号多条线、身份按线授予、数据按线隔离。

这是产品的核心使用方式：旅伴 Agent 与教育 Agent 各有一个数据团队，
有的人只属于一条线，有的专家同时支持两条线。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

ATTRIBUTES = {
    "province": "江苏",
    "grade": "初二",
    "subject": "数学",
    "publisher": "江苏凤凰教育出版社",
    "edition": "2025 版",
    "semester": "上册",
}

SAMPLE = """# 勾股定理

勾股定理是初中数学的重要知识点，直角三角形两条直角边的平方和等于斜边的平方。
"""


def invite(client, email: str, role: str = "editor") -> dict:
    response = client.post("/api/v1/members/invitations", json={"email": email, "role": role})
    assert response.status_code == 201, response.text
    return response.json()


def token_of(invitation: dict) -> str:
    return invitation["invite_path"].rsplit("/", 1)[-1]


def join(app, invitation: dict, *, password: str = "Passw0rd123", name: str = "新成员"):
    client = TestClient(app)
    response = client.post(
        f"/api/v1/invitations/{token_of(invitation)}/accept",
        json={"password": password, "name": name},
    )
    assert response.status_code == 201, response.text
    return client, response.json()


def create_batch(client, name: str = "八年级数学资料") -> dict:
    response = client.post(
        "/api/v1/batches",
        json={
            "name": name,
            "scope_type": "chain",
            "industry_code": "education",
            "chain_code": "basic-content",
            "enterprise_id": "demo-education",
            "purpose": "education_tutoring",
            "attributes": ATTRIBUTES,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def open_workspace(client, name: str, owner_email: str | None = None) -> dict:
    payload: dict = {"name": name, "description": f"{name} 的知识库"}
    if owner_email:
        payload["owner_email"] = owner_email
    response = client.post("/api/v1/workspaces", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def test_platform_admin_opens_product_line_for_existing_account(anonymous_client, client):
    invitation = invite(client, "cross@example.com", "editor")
    editor, _ = join(anonymous_client.app, invitation, name="跨线专家")
    try:
        before = editor.get("/api/v1/auth/me").json()
        assert before["user"]["role"] == "editor"
        assert len(before["workspaces"]) == 1

        opened = open_workspace(client, "旅伴 Agent", owner_email="cross@example.com")
        line = opened["workspace"]
        assert line["member_count"] == 1
        assert line["owners"] == ["跨线专家"]
        # 账号已存在，不需要再发一次邀请。
        assert opened["owner_invite_path"] is None

        switched = editor.post(
            "/api/v1/auth/workspace", json={"workspace_id": line["id"]}
        )
        assert switched.status_code == 200, switched.text
        me = switched.json()
        assert me["workspace"]["name"] == "旅伴 Agent"
        # 同一个人，换了产品线就是另一种身份：这里是管理员，不再是编辑。
        assert me["user"]["role"] == "owner"
        assert "deliver" in me["permissions"]
        assert {item["name"] for item in me["workspaces"]} >= {"旅伴 Agent"}

        # 切回原产品线，身份跟着回去。
        back = editor.post(
            "/api/v1/auth/workspace",
            json={"workspace_id": before["workspace"]["id"]},
        )
        assert back.status_code == 200, back.text
        assert back.json()["user"]["role"] == "editor"
        assert "deliver" not in back.json()["permissions"]
    finally:
        editor.close()


def test_batches_do_not_leak_across_product_lines(anonymous_client, client):
    invitation = invite(client, "scoped@example.com", "editor")
    editor, _ = join(anonymous_client.app, invitation, name="分线编辑")
    line = open_workspace(client, "旅伴 Agent", owner_email="scoped@example.com")["workspace"]
    try:
        default_line = editor.get("/api/v1/auth/me").json()["workspace"]["id"]
        editor.post("/api/v1/auth/workspace", json={"workspace_id": line["id"]})
        batch = create_batch(editor, "旅伴讲解词")
        assert editor.get(f"/api/v1/batches/{batch['id']}").status_code == 200

        editor.post("/api/v1/auth/workspace", json={"workspace_id": default_line})

        # 换一条线之后，另一条线的批次必须 404 而不是 403：
        # 403 会告诉对方「这里有东西但你不能看」。
        assert editor.get(f"/api/v1/batches/{batch['id']}").status_code == 404
        assert editor.get("/api/v1/batches").json() == []

        editor.post("/api/v1/auth/workspace", json={"workspace_id": line["id"]})
        assert editor.get(f"/api/v1/batches/{batch['id']}").status_code == 200
    finally:
        editor.close()


def test_removing_member_only_affects_one_product_line(anonymous_client, client):
    default_line = client.get("/api/v1/auth/me").json()["workspace"]["id"]
    invitation = invite(client, "twoline@example.com", "editor")
    member, account = join(anonymous_client.app, invitation, name="双线成员")
    # 平台管理员自己当负责人的第二条线：这样移除别人时不会撞上「至少一位管理员」。
    line = open_workspace(client, "旅伴 Agent")["workspace"]
    try:
        client.post("/api/v1/auth/workspace", json={"workspace_id": line["id"]})
        second = client.post(
            "/api/v1/members/invitations",
            json={"email": "twoline@example.com", "role": "reviewer"},
        )
        assert second.status_code == 201, second.text
        joined = member.post(
            f"/api/v1/invitations/{token_of(second.json())}/accept", json={"password": ""}
        )
        assert joined.status_code == 201, joined.text
        assert {item["name"] for item in joined.json()["workspaces"]} >= {"旅伴 Agent"}

        client.post("/api/v1/auth/workspace", json={"workspace_id": default_line})
        members = client.get("/api/v1/members").json()
        row = next(item for item in members if item["id"] == account["user"]["id"])
        assert row["other_workspaces"] == 1

        removed = client.delete(f"/api/v1/members/{account['user']['id']}")
        assert removed.status_code == 200
        assert removed.json()["is_active"] is False

        # 只失去教育线，旅伴线照常可用。
        member.post("/api/v1/auth/workspace", json={"workspace_id": line["id"]})
        assert member.get("/api/v1/auth/me").status_code == 200
        assert member.get("/api/v1/batches").status_code == 200

        # 把最后一条线也撤掉，账号才一起停用。
        client.post("/api/v1/auth/workspace", json={"workspace_id": line["id"]})
        removed_again = client.delete(f"/api/v1/members/{account['user']['id']}")
        assert removed_again.status_code == 200, removed_again.text
        assert removed_again.json()["is_active"] is False
        assert member.get("/api/v1/auth/me").status_code == 401

    finally:
        member.close()


def test_viewer_cannot_open_product_line(client):
    invitation = invite(client, "plain@example.com", "viewer")
    viewer, _ = join(client.app, invitation)
    try:
        response = viewer.post("/api/v1/workspaces", json={"name": "不该开出来的线"})
        assert response.status_code == 403
        assert "平台管理员" in response.json()["detail"]
    finally:
        viewer.close()


def test_existing_account_can_be_invited_to_another_line(anonymous_client, client):
    invitation = invite(client, "teacher@example.com", "editor")
    teacher, account = join(anonymous_client.app, invitation, name="王老师")
    try:
        line = open_workspace(client, "文旅 Agent")["workspace"]
        # 平台管理员进了这条线，再邀请另一条线的老师，这次该被允许。
        client.post("/api/v1/auth/workspace", json={"workspace_id": line["id"]})
        again = client.post(
            "/api/v1/members/invitations",
            json={"email": "teacher@example.com", "role": "reviewer"},
        )
        assert again.status_code == 201, again.text
        assert again.json()["existing_account"] is True

        preview = anonymous_client.get(f"/api/v1/invitations/{token_of(again.json())}")
        assert preview.json()["existing_account"] is True

        # 未登录直接接受会失败：否则谁拿到链接都能把别人塞进一条产品线。
        anonymous_client.cookies.clear()
        blocked = anonymous_client.post(
            f"/api/v1/invitations/{token_of(again.json())}/accept",
            json={"password": "Passw0rd123"},
        )
        assert blocked.status_code == 400
        assert "已有账号" in blocked.json()["detail"]

        # 本人登录后接受即可，不需要重新设密码建账号。
        joined = teacher.post(
            f"/api/v1/invitations/{token_of(again.json())}/accept", json={"password": ""}
        )
        assert joined.status_code == 201, joined.text
        assert {item["name"] for item in joined.json()["workspaces"]} >= {"文旅 Agent"}
        assert joined.json()["workspace"]["name"] == "文旅 Agent"
        assert joined.json()["user"]["role"] == "reviewer"
        assert account["user"]["id"] == joined.json()["user"]["id"]
    finally:
        teacher.close()
