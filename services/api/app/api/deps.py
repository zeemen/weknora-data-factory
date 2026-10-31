from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User, Workspace
from app.permissions import PERMISSION_LABELS, has_permission, role_label
from app.services.accounts import resolve_session


@dataclass(frozen=True)
class Principal:
    """一次请求的登录主体：谁在操作、属于哪个工作区。"""

    user: User
    workspace: Workspace

    @property
    def workspace_id(self) -> str:
        return self.workspace.id

    def can(self, permission: str) -> bool:
        return has_permission(self.user.role, permission)


def extract_token(request: Request) -> str:
    settings = request.app.state.settings
    token = request.cookies.get(settings.session_cookie_name, "")
    if token:
        return token
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return ""


def get_principal(
    request: Request, session: Session = Depends(get_db)
) -> Principal:
    token = extract_token(request)
    user = resolve_session(session, token) if token else None
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登录已过期，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.is_active:
        raise HTTPException(status_code=401, detail="账号已被停用，请联系工作区管理员")
    workspace = session.get(Workspace, user.workspace_id)
    if not workspace:
        raise HTTPException(status_code=403, detail="账号所属工作区不存在")
    return Principal(user=user, workspace=workspace)


def require_permission(permission: str) -> Callable[..., Principal]:
    """按权限点拦截写操作。

    文案直接说清楚“缺什么、找谁”，避免用户对着 403 猜半天。
    """

    def dependency(principal: Principal = Depends(get_principal)) -> Principal:
        if not principal.can(permission):
            action = PERMISSION_LABELS.get(permission, "执行该操作")
            raise HTTPException(
                status_code=403,
                detail=(
                    f"当前角色是「{role_label(principal.user.role)}」，"
                    f"没有{action}的权限，请联系工作区管理员调整角色。"
                ),
            )
        return principal

    return dependency
