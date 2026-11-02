from __future__ import annotations

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from app.models import User
from app.permissions import permissions_for, role_label
from app.services.tenancy import resolve_access, switchable

from .deps import Principal


def principal_for(session: Session, user: User, workspace_id: str | None = None) -> Principal:
    """登录成功后确定「站在哪条产品线上」。

    刚注册的人只有一条线；老账号可能有多条，优先用传进来的（会话记住的），
    否则落在最早加入的那条。
    """
    access = resolve_access(session, user, workspace_id)
    if access is None:
        raise HTTPException(
            status_code=403,
            detail="该账号还没有加入任何 Agent 产品线，请让产品线管理员邀请你",
        )
    return Principal(user=user, workspace=access.workspace, membership=access.membership)


def auth_payload(request: Request, principal: Principal, session: Session) -> dict:
    """登录、注册、接受邀请、读取会话共用同一份账号载荷。

    顺带把「我能进哪些 Agent 产品线」一起返回：前端切换器靠它渲染，
    省掉一次额外请求，也避免切换列表和当前身份对不上。
    """
    settings = request.app.state.settings
    accesses = switchable(session, principal.user)
    workspaces = [
        {
            "id": access.workspace.id,
            "name": access.workspace.name,
            "slug": access.workspace.slug,
            "description": access.workspace.description or "",
            "role": access.role,
            "role_label": role_label(access.role),
            "is_member": access.membership is not None,
            "is_current": access.workspace.id == principal.workspace.id,
        }
        for access in accesses
    ]
    return {
        "user": {
            "id": principal.user.id,
            "email": principal.user.email,
            "name": principal.user.name,
            "role": principal.role,
            "role_label": role_label(principal.role),
            "is_demo": principal.user.is_demo,
            "is_platform_admin": bool(principal.user.is_platform_admin),
        },
        "workspace": {
            "id": principal.workspace.id,
            "name": principal.workspace.name,
            "slug": principal.workspace.slug,
            "description": principal.workspace.description or "",
        },
        "workspaces": workspaces,
        "permissions": permissions_for(principal.role),
        "demo_login_enabled": settings.demo_login_enabled,
    }
