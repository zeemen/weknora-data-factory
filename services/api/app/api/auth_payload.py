from __future__ import annotations

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from app.models import User, Workspace
from app.permissions import permissions_for, role_label

from .deps import Principal


def principal_for(session: Session, user: User) -> Principal:
    workspace = session.get(Workspace, user.workspace_id)
    if not workspace:
        raise HTTPException(status_code=403, detail="账号所属工作区不存在")
    return Principal(user=user, workspace=workspace)


def auth_payload(request: Request, principal: Principal) -> dict:
    """登录、注册、接受邀请、读取会话共用同一份账号载荷。"""
    settings = request.app.state.settings
    return {
        "user": {
            "id": principal.user.id,
            "email": principal.user.email,
            "name": principal.user.name,
            "role": principal.user.role,
            "role_label": role_label(principal.user.role),
            "is_demo": principal.user.is_demo,
        },
        "workspace": {
            "id": principal.workspace.id,
            "name": principal.workspace.name,
            "slug": principal.workspace.slug,
        },
        "permissions": permissions_for(principal.user.role),
        "demo_login_enabled": settings.demo_login_enabled,
    }
