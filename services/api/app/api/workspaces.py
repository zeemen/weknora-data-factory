"""Agent 产品线的开通与盘点。

产品线的边界是「一个 Agent 产品 = 一个工作区」：旅伴 Agent 和教育 Agent
各有自己的资料、成员、交付记录。开通产品线是平台运营方的动作，数据团队
只在自己那条线里活动。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User, Workspace
from app.permissions import ROLE_OWNER, role_label
from app.schemas import (
    WorkspaceCreate,
    WorkspaceCreated,
    WorkspaceDetail,
    WorkspaceUpdate,
)
from app.security import validate_email
from app.services.members import MemberError, create_invitation, invite_path
from app.services.tenancy import (
    WorkspaceNotFound,
    active_access,
    create_workspace,
    ensure_membership,
    membership_for,
    mirror_primary,
    require_workspace,
    switchable,
    workspace_stats,
)

from .deps import Principal, get_principal, require_platform_admin

router = APIRouter(tags=["workspaces"])


def _detail(session: Session, workspace: Workspace, role: str) -> dict:
    stats = workspace_stats(session, workspace.id)
    return {
        "id": workspace.id,
        "name": workspace.name,
        "slug": workspace.slug,
        "description": workspace.description or "",
        "is_active": workspace.is_active,
        "member_count": stats["member_count"],
        "batch_count": stats["batch_count"],
        "unit_count": stats["unit_count"],
        "open_issues": stats["open_issues"],
        "owners": stats["owners"],
        "last_delivery_at": stats["last_delivery_at"],
        "created_at": workspace.created_at,
        "role": role,
        "role_label": role_label(role),
    }


@router.get("/workspaces", response_model=list[WorkspaceDetail])
def list_workspaces(
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db)
) -> list[dict]:
    """我能进的 Agent 产品线。

    平台管理员看到全部（含还不是成员的），数据团队成员只看到自己加入的 ——
    别家产品线的规模不属于他能知道的信息。
    """
    return [_detail(session, access.workspace, access.role) for access in switchable(session, principal.user)]


@router.post("/workspaces", response_model=WorkspaceCreated, status_code=201)
def open_workspace(
    payload: WorkspaceCreate,
    principal: Principal = Depends(require_platform_admin),
    session: Session = Depends(get_db),
) -> dict:
    """开通一条 Agent 产品线，并落下第一位负责人。

    不指定负责人时，开通者自己就是负责人：一条没有任何管理员的线，
    后面谁都改不了成员，等于刚建好就锁死。
    """
    workspace = create_workspace(
        session,
        name=payload.name,
        description=payload.description,
        actor=principal.user,
    )

    invite_link: str | None = None
    owner_email: str | None = None
    if payload.owner_email:
        try:
            owner_email = validate_email(payload.owner_email)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        existing = session.scalar(select(User).where(User.email == owner_email))
        if existing is not None:
            ensure_membership(
                session,
                workspace_id=workspace.id,
                user_id=existing.id,
                role=ROLE_OWNER,
            )
            mirror_primary(session, existing)
            message = f"已开通「{workspace.name}」，并把 {owner_email} 设为管理员"
        else:
            try:
                invitation, token = create_invitation(
                    session,
                    workspace=workspace,
                    inviter=principal.user,
                    email=owner_email,
                    role=ROLE_OWNER,
                    allow_owner=True,
                )
            except MemberError as exc:
                raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
            invite_link = invite_path(token)
            message = (
                f"已开通「{workspace.name}」，管理员邀请链接已生成，"
                "把链接发给负责人设置密码即可"
            )
    else:
        ensure_membership(
            session,
            workspace_id=workspace.id,
            user_id=principal.user.id,
            role=ROLE_OWNER,
        )
        mirror_primary(session, principal.user)
        message = f"已开通「{workspace.name}」，你被设为该产品线的管理员"

    session.commit()
    session.refresh(workspace)
    return {
        "workspace": _detail(session, workspace, ROLE_OWNER),
        "owner_invite_path": invite_link,
        "owner_email": owner_email,
        "message": message,
    }


@router.patch("/workspaces/{workspace_id}", response_model=WorkspaceDetail)
def update_workspace(
    workspace_id: str,
    payload: WorkspaceUpdate,
    principal: Principal = Depends(require_platform_admin),
    session: Session = Depends(get_db),
) -> dict:
    try:
        workspace = require_workspace(session, workspace_id)
    except WorkspaceNotFound as exc:
        raise HTTPException(status_code=404, detail=exc.message) from exc
    if payload.name is not None:
        workspace.name = payload.name.strip()[:120]
    if payload.description is not None:
        workspace.description = payload.description.strip()[:1000]
    session.commit()
    session.refresh(workspace)

    membership = membership_for(
        session, workspace_id=workspace.id, user_id=principal.user.id
    )
    role = membership.role if membership and membership.is_active else ROLE_OWNER
    return _detail(session, workspace, role)


@router.get("/platform/overview", response_model=list[WorkspaceDetail])
def platform_overview(
    principal: Principal = Depends(require_platform_admin),
    session: Session = Depends(get_db),
) -> list[dict]:
    """平台视角：所有产品线各有多少人、多少批次、多少待确认问题。"""
    workspaces = list(session.scalars(select(Workspace).order_by(Workspace.created_at)))
    payload = []
    for workspace in workspaces:
        mine = [
            access
            for access in active_access(session, principal.user)
            if access.workspace.id == workspace.id
        ]
        payload.append(_detail(session, workspace, mine[0].role if mine else ROLE_OWNER))
    return payload
