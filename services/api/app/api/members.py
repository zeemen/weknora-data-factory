from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Invitation, User
from app.permissions import (
    PERM_MEMBER_MANAGE,
    ROLE_DESCRIPTIONS,
    ROLE_LABELS,
    ROLE_ORDER,
    permissions_for,
)
from app.schemas import (
    AcceptInvitationRequest,
    AuthResponse,
    InvitationCreate,
    InvitationPreview,
    InvitationResponse,
    MemberResponse,
    MemberRoleUpdate,
    RoleOption,
)
from app.services.accounts import resolve_session
from app.services.members import (
    MemberError,
    MemberRow,
    accept_invitation,
    change_role,
    create_invitation,
    deactivate_member,
    invite_path,
    list_invitations,
    list_members,
    resolve_invitation,
    revoke_invitation,
)
from app.services.tenancy import active_access

from .auth_payload import auth_payload, principal_for
from .cookies import start_session
from .deps import Principal, extract_token, get_principal, require_permission

router = APIRouter(tags=["members"])


def _fail(exc: MemberError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.message)


def _other_workspaces(session: Session, user: User, workspace_id: str) -> int:
    """此人在这条线之外还属于几条线。移除前要能看出会不会断掉别的产品线。"""
    others = [
        access
        for access in active_access(session, user)
        if access.workspace.id != workspace_id
    ]
    return len(others)


def _member_payload(
    session: Session, row: MemberRow, current_user_id: str, workspace_id: str
) -> dict:
    user = row.user
    role = row.membership.role
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "role": role,
        "role_label": ROLE_LABELS.get(role, role),
        "is_active": user.is_active and row.membership.is_active,
        "is_demo": user.is_demo,
        "is_self": user.id == current_user_id,
        "is_platform_admin": bool(user.is_platform_admin),
        "other_workspaces": _other_workspaces(session, user, workspace_id),
        "last_login_at": user.last_login_at,
        "created_at": user.created_at,
    }


def _invitation_payload(
    invitation: Invitation, inviter: User | None, token: str | None = None
) -> dict:
    return {
        "id": invitation.id,
        "email": invitation.email,
        "role": invitation.role,
        "role_label": ROLE_LABELS.get(invitation.role, invitation.role),
        "status": invitation.status,
        "invite_path": invite_path(token) if token else None,
        "invited_by_name": inviter.name if inviter else None,
        "existing_account": invitation.user_id is not None,
        "expires_at": invitation.expires_at,
        "created_at": invitation.created_at,
    }


@router.get("/members", response_model=list[MemberResponse])
def read_members(
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db)
) -> list[dict]:
    members = list_members(session, principal.workspace_id)
    return [
        _member_payload(session, member, principal.user.id, principal.workspace_id)
        for member in members
    ]


@router.get("/members/roles", response_model=list[RoleOption])
def read_roles(principal: Principal = Depends(get_principal)) -> list[dict]:
    return [
        {
            "value": role,
            "label": ROLE_LABELS[role],
            "description": ROLE_DESCRIPTIONS[role],
            "permissions": permissions_for(role),
        }
        for role in ROLE_ORDER
    ]


@router.patch("/members/{user_id}", response_model=MemberResponse)
def update_member_role(
    user_id: str,
    payload: MemberRoleUpdate,
    principal: Principal = Depends(require_permission(PERM_MEMBER_MANAGE)),
    session: Session = Depends(get_db),
) -> dict:
    try:
        row = change_role(
            session, workspace_id=principal.workspace_id, user_id=user_id, role=payload.role
        )
    except MemberError as exc:
        raise _fail(exc) from exc
    return _member_payload(session, row, principal.user.id, principal.workspace_id)


@router.delete("/members/{user_id}", response_model=MemberResponse)
def remove_member(
    user_id: str,
    principal: Principal = Depends(require_permission(PERM_MEMBER_MANAGE)),
    session: Session = Depends(get_db),
) -> dict:
    try:
        row = deactivate_member(
            session, workspace_id=principal.workspace_id, user_id=user_id, actor=principal.user
        )
    except MemberError as exc:
        raise _fail(exc) from exc
    return _member_payload(session, row, principal.user.id, principal.workspace_id)


@router.get("/members/invitations", response_model=list[InvitationResponse])
def read_invitations(
    principal: Principal = Depends(require_permission(PERM_MEMBER_MANAGE)),
    session: Session = Depends(get_db),
) -> list[dict]:
    invitations = list_invitations(session, principal.workspace_id)
    payload = []
    for invitation in invitations:
        inviter = session.get(User, invitation.invited_by) if invitation.invited_by else None
        payload.append(_invitation_payload(invitation, inviter))
    return payload


@router.post("/members/invitations", response_model=InvitationResponse, status_code=201)
def create_member_invitation(
    payload: InvitationCreate,
    principal: Principal = Depends(require_permission(PERM_MEMBER_MANAGE)),
    session: Session = Depends(get_db),
) -> dict:
    try:
        invitation, token = create_invitation(
            session,
            workspace=principal.workspace,
            inviter=principal.user,
            email=payload.email,
            role=payload.role,
        )
    except MemberError as exc:
        raise _fail(exc) from exc
    return _invitation_payload(invitation, principal.user, token)


@router.delete("/members/invitations/{invitation_id}", response_model=InvitationResponse)
def revoke_member_invitation(
    invitation_id: str,
    principal: Principal = Depends(require_permission(PERM_MEMBER_MANAGE)),
    session: Session = Depends(get_db),
) -> dict:
    try:
        invitation = revoke_invitation(session, principal.workspace_id, invitation_id)
    except MemberError as exc:
        raise _fail(exc) from exc
    inviter = session.get(User, invitation.invited_by) if invitation.invited_by else None
    return _invitation_payload(invitation, inviter)


@router.get("/invitations/{token}", response_model=InvitationPreview)
def preview_invitation(token: str, session: Session = Depends(get_db)) -> dict:
    try:
        invitation, workspace = resolve_invitation(session, token)
    except MemberError as exc:
        raise _fail(exc) from exc
    inviter = session.get(User, invitation.invited_by) if invitation.invited_by else None
    return {
        "workspace_name": workspace.name,
        "email": invitation.email,
        "role": invitation.role,
        "role_label": ROLE_LABELS.get(invitation.role, invitation.role),
        "invited_by_name": inviter.name if inviter else None,
        "existing_account": _has_account(session, invitation.email),
    }


def _has_account(session: Session, email: str) -> bool:
    return session.scalar(select(User.id).where(User.email == email)) is not None


@router.post("/invitations/{token}/accept", response_model=AuthResponse, status_code=201)
def accept_member_invitation(
    token: str,
    payload: AcceptInvitationRequest,
    request: Request,
    response: Response,
    session: Session = Depends(get_db),
) -> dict:
    actor = resolve_session(session, extract_token(request))
    try:
        user, workspace = accept_invitation(
            session, token, name=payload.name, password=payload.password, actor=actor
        )
    except MemberError as exc:
        raise _fail(exc) from exc

    start_session(request, response, session, user, workspace.id)
    return auth_payload(
        request, principal_for(session, user, workspace.id), session
    )
