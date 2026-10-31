"""成员与邀请的业务逻辑。

一个账号当前只属于一个工作区，因此“邀请成员”等于在目标工作区里开一个账号。
邀请走一次性链接：没有邮件通道也能用，且链接本身可撤销、可过期。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuthSession, Invitation, User, Workspace, utcnow
from app.permissions import INVITABLE_ROLES, ROLE_ORDER, ROLE_OWNER
from app.security import (
    generate_token,
    hash_password,
    hash_token,
    validate_email,
    validate_password,
)

INVITATION_TTL_DAYS = 7


class MemberError(Exception):
    """成员操作失败的统一基类，``status_code`` 供路由直接映射。"""

    status_code = 400

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class MemberNotFound(MemberError):
    status_code = 404


class InvitationInvalid(MemberError):
    status_code = 404


class MemberConflict(MemberError):
    status_code = 409


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _is_expired(invitation: Invitation) -> bool:
    return _as_utc(invitation.expires_at) <= utcnow()


def list_members(session: Session, workspace_id: str) -> list[User]:
    return list(
        session.scalars(
            select(User)
            .where(User.workspace_id == workspace_id)
            .order_by(User.created_at, User.email)
        )
    )


def _count_active_owners(session: Session, workspace_id: str) -> int:
    owners = session.scalars(
        select(User.id).where(
            User.workspace_id == workspace_id,
            User.role == ROLE_OWNER,
            User.is_active.is_(True),
        )
    )
    return len(list(owners))


def create_invitation(
    session: Session, *, workspace: Workspace, inviter: User, email: str, role: str
) -> tuple[Invitation, str]:
    if role not in INVITABLE_ROLES:
        raise MemberError("只能邀请编辑、审核或只读角色")
    normalized = validate_email(email)

    if session.scalar(select(User.id).where(User.email == normalized)):
        raise MemberConflict("该邮箱已经注册，请让对方用自己的账号登录后再加入")

    # 同一邮箱只保留最新一条待接受邀请，避免多条链接互相打脸。
    for previous in session.scalars(
        select(Invitation).where(
            Invitation.workspace_id == workspace.id,
            Invitation.email == normalized,
            Invitation.status == "pending",
        )
    ):
        previous.status = "revoked"

    token = generate_token()
    invitation = Invitation(
        workspace_id=workspace.id,
        email=normalized,
        role=role,
        token_hash=hash_token(token),
        invited_by=inviter.id,
        status="pending",
        expires_at=utcnow() + timedelta(days=INVITATION_TTL_DAYS),
    )
    session.add(invitation)
    session.commit()
    session.refresh(invitation)
    return invitation, token


def list_invitations(session: Session, workspace_id: str) -> list[Invitation]:
    invitations = list(
        session.scalars(
            select(Invitation)
            .where(Invitation.workspace_id == workspace_id, Invitation.status == "pending")
            .order_by(Invitation.created_at.desc())
        )
    )
    # 过期的顺手标记掉，列表里就不再出现“点不开的链接”。
    changed = False
    for invitation in invitations:
        if _is_expired(invitation):
            invitation.status = "expired"
            changed = True
    if changed:
        session.commit()
    return [item for item in invitations if item.status == "pending"]


def revoke_invitation(session: Session, workspace_id: str, invitation_id: str) -> Invitation:
    invitation = session.get(Invitation, invitation_id)
    if not invitation or invitation.workspace_id != workspace_id:
        raise InvitationInvalid("邀请不存在或已失效")
    if invitation.status == "pending":
        invitation.status = "revoked"
        session.commit()
    return invitation


def resolve_invitation(session: Session, token: str) -> tuple[Invitation, Workspace]:
    invitation = session.scalar(
        select(Invitation).where(Invitation.token_hash == hash_token(token or ""))
    )
    if not invitation or invitation.status != "pending":
        raise InvitationInvalid("邀请链接无效或已被撤销，请向管理员重新索取")
    if _is_expired(invitation):
        invitation.status = "expired"
        session.commit()
        raise InvitationInvalid("邀请链接已过期，请向管理员重新索取")
    workspace = session.get(Workspace, invitation.workspace_id)
    if not workspace:
        raise InvitationInvalid("邀请所属工作区已不存在")
    return invitation, workspace


def accept_invitation(
    session: Session, token: str, *, name: str | None, password: str
) -> User:
    invitation, workspace = resolve_invitation(session, token)
    validate_password(password)
    if session.scalar(select(User.id).where(User.email == invitation.email)):
        raise MemberConflict("该邮箱已经注册，请直接登录")

    salt, digest = hash_password(password)
    user = User(
        workspace_id=workspace.id,
        email=invitation.email,
        name=(name or invitation.email.split("@")[0]).strip()[:80],
        role=invitation.role,
        password_salt=salt,
        password_hash=digest,
    )
    session.add(user)
    session.flush()
    invitation.status = "accepted"
    invitation.accepted_at = utcnow()
    session.commit()
    session.refresh(user)
    return user


def change_role(session: Session, *, workspace_id: str, user_id: str, role: str) -> User:
    if role not in ROLE_ORDER:
        raise MemberError("未知的角色")
    user = session.get(User, user_id)
    if not user or user.workspace_id != workspace_id:
        raise MemberNotFound("成员不存在")
    if user.role == role:
        return user
    if user.role == ROLE_OWNER and _count_active_owners(session, workspace_id) <= 1:
        raise MemberError("工作区至少需要一位管理员，请先把其他成员设为管理员")
    user.role = role
    session.commit()
    session.refresh(user)
    return user


def deactivate_member(session: Session, *, workspace_id: str, user_id: str, actor: User) -> User:
    user = session.get(User, user_id)
    if not user or user.workspace_id != workspace_id:
        raise MemberNotFound("成员不存在")
    if user.id == actor.id:
        raise MemberError("不能移除自己，请让其他管理员操作")
    if not user.is_active:
        return user
    if user.role == ROLE_OWNER and _count_active_owners(session, workspace_id) <= 1:
        raise MemberError("工作区至少需要一位管理员")
    user.is_active = False
    # 停用同时清空该成员的会话，避免已登录的标签页继续操作。
    for record in session.scalars(select(AuthSession).where(AuthSession.user_id == user.id)):
        session.delete(record)
    session.commit()
    session.refresh(user)
    return user


def invite_path(token: str) -> str:
    """前端自行拼接域名，这里只给出相对路径。"""
    return f"/invite/{token}"
