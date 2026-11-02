from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Membership, User, Workspace
from app.permissions import PERMISSION_LABELS, ROLE_OWNER, ROLE_VIEWER, has_permission, role_label
from app.services.accounts import resolve_session_record
from app.services.tenancy import resolve_access


@dataclass(frozen=True)
class Principal:
    """一次请求的登录主体：谁在操作、站在哪条 Agent 产品线上、是什么角色。

    角色来自成员资格而不是账号：同一个人在两条产品线上可以是两种身份。
    极少数没有成员资格的主体只有平台管理员（跨线排障），按管理员处理。
    """

    user: User
    workspace: Workspace
    membership: Membership | None = None

    @property
    def workspace_id(self) -> str:
        return self.workspace.id

    @property
    def role(self) -> str:
        if self.membership is not None:
            return self.membership.role
        return ROLE_OWNER if self.user.is_platform_admin else ROLE_VIEWER

    @property
    def is_platform_admin(self) -> bool:
        return bool(self.user.is_platform_admin)

    def can(self, permission: str) -> bool:
        return has_permission(self.role, permission)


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
    record = resolve_session_record(session, token) if token else None
    user = session.get(User, record.user_id) if record else None
    if not record or not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登录已过期，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.is_active:
        raise HTTPException(status_code=401, detail="账号已被停用，请联系产品线管理员")
    access = resolve_access(session, user, record.workspace_id)
    if access is None:
        raise HTTPException(
            status_code=403,
            detail="该账号还没有加入任何 Agent 产品线，请让产品线管理员邀请你",
        )
    return Principal(
        user=user, workspace=access.workspace, membership=access.membership
    )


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
                    f"你在「{principal.workspace.name}」的角色是「{role_label(principal.role)}」，"
                    f"没有{action}的权限，请联系该产品线管理员调整角色。"
                ),
            )
        return principal

    return dependency


def require_platform_admin(
    principal: Principal = Depends(get_principal),
) -> Principal:
    if not principal.user.is_platform_admin:
        raise HTTPException(status_code=403, detail="只有平台管理员可以管理 Agent 产品线")
    return principal
