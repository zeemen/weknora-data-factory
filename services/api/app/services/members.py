"""成员、角色与邀请。

角色挂在「人 × 产品线」的成员资格上，不挂在账号上：一个人可以同时在教育线
做审核、在旅伴线只读，两条线互不影响。邀请因此也要能发给已有账号的人 ——
同一批专家不该为了第二条产品线再注册一个邮箱。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Invitation, Membership, User, Workspace, utcnow
from app.permissions import INVITABLE_ROLES, ROLE_ORDER, ROLE_OWNER
from app.security import (
    generate_token,
    hash_password,
    hash_token,
    validate_email,
    validate_password,
)
from app.services.tenancy import (
    active_access,
    deactivate_account_sessions,
    ensure_membership,
    membership_for,
    mirror_primary,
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


@dataclass(frozen=True)
class MemberRow:
    """成员列表的一行：人 + 他在这条产品线里的身份。"""

    user: User
    membership: Membership


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _is_expired(invitation: Invitation) -> bool:
    return _as_utc(invitation.expires_at) <= utcnow()


def list_members(session: Session, workspace_id: str) -> list[MemberRow]:
    rows = session.execute(
        select(User, Membership)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.workspace_id == workspace_id)
        .order_by(Membership.created_at, User.email)
    ).all()
    return [MemberRow(user=user, membership=membership) for user, membership in rows]


def _count_active_owners(session: Session, workspace_id: str) -> int:
    owners = session.scalars(
        select(Membership.id).where(
            Membership.workspace_id == workspace_id,
            Membership.role == ROLE_OWNER,
            Membership.is_active.is_(True),
        )
    )
    return len(list(owners))


def create_invitation(
    session: Session,
    *,
    workspace: Workspace,
    inviter: User,
    email: str,
    role: str,
    allow_owner: bool = False,
) -> tuple[Invitation, str]:
    allowed = INVITABLE_ROLES + ((ROLE_OWNER,) if allow_owner else ())
    if role not in allowed:
        raise MemberError("只能邀请编辑、审核或只读角色")
    normalized = validate_email(email)

    existing = session.scalar(select(User).where(User.email == normalized))
    if existing is not None:
        current = membership_for(
            session, workspace_id=workspace.id, user_id=existing.id
        )
        if current is not None and current.is_active:
            raise MemberConflict("该邮箱已经是本条产品线的成员，无需重复邀请")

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
        # 已有账号的人不需要再建账号：接受时走「登录后加入」。
        user_id=existing.id if existing else None,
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
        raise InvitationInvalid("邀请所属产品线已不存在")
    return invitation, workspace


def accept_invitation(
    session: Session,
    token: str,
    *,
    name: str | None,
    password: str,
    actor: User | None = None,
) -> tuple[User, Workspace]:
    """接受邀请。两种情形：

    * 新邮箱：设密码建账号，同时加入产品线；
    * 已有账号：必须由该账号本人登录后接受（否则谁都可能把别人塞进一条线）。

    返回加入的产品线，好让这次会话直接落在那条线上 —— 刚被拉进旅伴线的人
    应该看到旅伴线的资料，而不是他原来那条线。
    """
    invitation, workspace = resolve_invitation(session, token)

    joined = session.scalar(
        select(User).where(User.email == invitation.email)
    )
    if joined is not None:
        if actor is None or actor.id != joined.id:
            raise MemberError("该邮箱已有账号，请先用该账号登录，再打开邀请链接加入")
        ensure_membership(
            session,
            workspace_id=workspace.id,
            user_id=joined.id,
            role=invitation.role,
        )
        mirror_primary(session, joined)
        invitation.status = "accepted"
        invitation.accepted_at = utcnow()
        session.commit()
        session.refresh(joined)
        return joined, workspace

    validate_password(password)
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
    ensure_membership(
        session, workspace_id=workspace.id, user_id=user.id, role=invitation.role
    )
    invitation.status = "accepted"
    invitation.accepted_at = utcnow()
    session.commit()
    session.refresh(user)
    return user, workspace


def change_role(
    session: Session, *, workspace_id: str, user_id: str, role: str
) -> MemberRow:
    if role not in ROLE_ORDER:
        raise MemberError("未知的角色")
    membership = membership_for(session, workspace_id=workspace_id, user_id=user_id)
    user = session.get(User, user_id)
    if membership is None or user is None:
        raise MemberNotFound("成员不存在")
    if membership.role == role:
        return MemberRow(user=user, membership=membership)
    if membership.role == ROLE_OWNER and _count_active_owners(session, workspace_id) <= 1:
        raise MemberError("产品线至少需要一位管理员，请先把其他成员设为管理员")
    membership.role = role
    mirror_primary(session, user)
    session.commit()
    session.refresh(membership)
    return MemberRow(user=user, membership=membership)


def deactivate_member(
    session: Session, *, workspace_id: str, user_id: str, actor: User
) -> MemberRow:
    """把成员移出本条产品线。

    只撤这一条线的资格：他还可能在另一条线上做审核。只有当他一条线都不剩了，
    账号才一起停用 —— 否则「移除」会变成跨产品线的越权操作。
    """
    membership = membership_for(session, workspace_id=workspace_id, user_id=user_id)
    user = session.get(User, user_id)
    if membership is None or user is None:
        raise MemberNotFound("成员不存在")
    if user.id == actor.id:
        raise MemberError("不能移除自己，请让其他管理员操作")
    if not membership.is_active:
        return MemberRow(user=user, membership=membership)
    if membership.role == ROLE_OWNER and _count_active_owners(session, workspace_id) <= 1:
        raise MemberError("产品线至少需要一位管理员")

    membership.is_active = False
    remaining = [item for item in active_access(session, user) if item.workspace.id != workspace_id]
    if not remaining:
        user.is_active = False
        deactivate_account_sessions(session, user.id)
    mirror_primary(session, user)
    session.commit()
    session.refresh(membership)
    return MemberRow(user=user, membership=membership)


def invite_path(token: str) -> str:
    """前端自行拼接域名，这里只给出相对路径。"""
    return f"/invite/{token}"
