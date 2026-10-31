from __future__ import annotations

# 与 conftest.py 中初始化设置保持一致：首次启动自动创建的示范工作区管理员。
BOOTSTRAP_EMAIL = "admin@zhishi.local"
BOOTSTRAP_PASSWORD = "zhishi-2026"

BATCH_PAYLOAD = {
    "name": "九年级化学·金属活动性",
    "scope_type": "chain",
    "industry_code": "education",
    "chain_code": "basic-content",
    "enterprise_id": "demo-education",
    "purpose": "education_tutoring",
    "attributes": {
        "province": "江苏",
        "grade": "初三",
        "subject": "化学",
        "publisher": "人民教育出版社",
        "edition": "2025 版",
        "semester": "上册",
    },
}


def test_anonymous_request_is_rejected(anonymous_client):
    assert anonymous_client.get("/api/v1/batches").status_code == 401
    assert anonymous_client.get("/api/v1/auth/me").status_code == 401


def test_login_returns_workspace_and_session(anonymous_client):
    response = anonymous_client.post(
        "/api/v1/auth/login",
        json={"email": BOOTSTRAP_EMAIL, "password": BOOTSTRAP_PASSWORD},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["user"]["email"] == BOOTSTRAP_EMAIL
    assert data["workspace"]["name"] == "示范工作区"
    assert "kh_session" in response.cookies

    me = anonymous_client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["workspace"]["id"] == data["workspace"]["id"]


def test_wrong_password_is_rejected(anonymous_client):
    response = anonymous_client.post(
        "/api/v1/auth/login",
        json={"email": BOOTSTRAP_EMAIL, "password": "wrong-password-1"},
    )
    assert response.status_code == 401


def test_register_creates_isolated_workspace(tenant_factory, client):
    tenant = tenant_factory("星河教育", "xinghe@example.com")
    me = tenant.get("/api/v1/auth/me").json()
    assert me["workspace"]["name"] == "星河教育"
    assert me["user"]["role"] == "owner"

    # 新工作区看不到示范工作区的批次
    assert tenant.get("/api/v1/batches").json() == []
    created = client.post("/api/v1/batches", json=BATCH_PAYLOAD)
    assert created.status_code == 201
    batch_id = created.json()["id"]
    assert tenant.get(f"/api/v1/batches/{batch_id}").status_code == 404
    # 跨租户不能改写别人批次下的待确认项
    assert tenant.get("/api/v1/units").json()["total"] == 0


def test_duplicate_email_and_weak_password_are_rejected(anonymous_client):
    duplicate = anonymous_client.post(
        "/api/v1/auth/register",
        json={"email": BOOTSTRAP_EMAIL, "password": "Passw0rd123", "workspace_name": "重复"},
    )
    assert duplicate.status_code == 409

    weak = anonymous_client.post(
        "/api/v1/auth/register",
        json={"email": "weak@example.com", "password": "12345678", "workspace_name": "弱口令"},
    )
    assert weak.status_code == 400
    assert "字母和数字" in weak.json()["detail"]


def test_demo_login_lands_in_a_seeded_workspace(anonymous_client, client):
    response = anonymous_client.post("/api/v1/auth/demo")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["user"]["is_demo"] is True
    assert payload["workspace"]["name"] == "演示工作区"

    # 演示工作区预置了处理好的示例批次，打开就能看懂产品产出。
    demo_batches = anonymous_client.get("/api/v1/batches").json()
    assert len(demo_batches) >= 2
    assert all(batch["total_units"] > 0 for batch in demo_batches)

    # 演示数据与管理员工作区互不可见。
    assert client.get("/api/v1/batches").json() == []


def test_logout_revokes_session(anonymous_client):
    anonymous_client.post(
        "/api/v1/auth/login",
        json={"email": BOOTSTRAP_EMAIL, "password": BOOTSTRAP_PASSWORD},
    )
    assert anonymous_client.get("/api/v1/auth/me").status_code == 200
    assert anonymous_client.post("/api/v1/auth/logout").status_code == 204
    assert anonymous_client.get("/api/v1/auth/me").status_code == 401


def test_issue_from_other_workspace_cannot_be_resolved(tenant_factory, client):
    batch = client.post("/api/v1/batches", json={**BATCH_PAYLOAD, "attributes": {}}).json()
    client.post(
        f"/api/v1/batches/{batch['id']}/assets",
        files=[("files", ("a.md", "# 标题\n\n正文内容足够长，用来触发分类缺失的待确认项。".encode(), "text/markdown"))],
    )
    client.post(f"/api/v1/batches/{batch['id']}/process")
    detail = client.get(f"/api/v1/batches/{batch['id']}").json()
    assert detail["issues"]

    tenant = tenant_factory("旁观者", "onlooker@example.com")
    response = tenant.patch(f"/api/v1/issues/{detail['issues'][0]['id']}", json={"status": "resolved"})
    assert response.status_code == 404
