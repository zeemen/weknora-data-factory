"""Agent 产品线与成员资格。

产品按「一条 Agent 产品线 = 一个工作区」切分：旅伴 Agent 和教育 Agent 各有
自己的资料、成员和交付记录。人只有一个账号，靠 ``Membership`` 加入多条线，
角色按线授予 —— 同一个人可以在教育线审核、在旅伴线只读。
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Batch,
    Delivery,
    KnowledgeUnit,
    Membership,
    QualityIssue,
    User,
    Workspace,
)
from app.permissions import ROLE_OWNER, ROLE_VIEWER


class TenancyError(Exception):
    """产品线操作的失败基类，``status_code`` 供路由直接映射。"""

    status_code = 400

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class WorkspaceNotFound(TenancyError):
    status_code = 404


class WorkspaceConflict(TenancyError):
    status_code = 409


@dataclass(frozen=True)
class WorkspaceAccess:
    """一次「我在这条线上是谁」的解析结果。"""

    workspace: Workspace
    membership: Membership | None

    @property
    def role(self) -> str:
        return self.membership.role if self.membership else ROLE_VIEWER


def slugify(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return base or f"ws-{secrets.token_hex(3)}"


def unique_slug(session: Session, base: str) -> str:
    slug = base
    suffix = 1
    while session.scalar(select(Workspace.id).where(Workspace.slug == slug)):
        suffix += 1
        slug = f"{base}-{suffix}"
    return slug


def ensure_membership(
    session: Session,
    *,
    workspace_id: str,
    user_id: str,
    role: str,
    activate: bool = True,
) -> Membership:
    """加入产品线；已存在则复用原行，不产生重复成员。"""
    membership = session.scalar(
        select(Membership).where(
            Membership.workspace_id == workspace_id, Membership.user_id == user_id
        )
    )
    if membership is None:
        membership = Membership(
            workspace_id=workspace_id, user_id=user_id, role=role, is_active=activate
        )
        session.add(membership)
        session.flush()
    else:
        membership.role = role
        membership.is_active = activate
    return membership


def membership_for(
    session: Session, *, workspace_id: str, user_id: str
) -> Membership | None:
    return session.scalar(
        select(Membership).where(
            Membership.workspace_id == workspace_id, Membership.user_id == user_id
        )
    )


def list_access(session: Session, user: User) -> list[WorkspaceAccess]:
    """这个人能进的产品线，按加入时间排序。

    平台管理员没有成员资格也能进任意产品线（用于排障与规模盘点），
    因此这里额外把他自己的线排在前面、不代表完整清单。
    """
    rows = session.execute(
        select(Workspace, Membership)
        .join(Membership, Membership.workspace_id == Workspace.id)
        .where(Membership.user_id == user.id)
        .order_by(Membership.created_at, Workspace.created_at)
    ).all()
    return [WorkspaceAccess(workspace=workspace, membership=membership) for workspace, membership in rows]


def active_access(session: Session, user: User) -> list[WorkspaceAccess]:
    return [item for item in list_access(session, user) if item.membership and item.membership.is_active]


def switchable(session: Session, user: User) -> list[WorkspaceAccess]:
    """可切换的产品线清单。

    平台管理员要能在所有产品线之间跳转（否则开通完一条线进不去），
    普通成员只看到自己加入且仍有效的那些。
    """
    if not user.is_platform_admin:
        return active_access(session, user)
    workspaces = list(session.scalars(select(Workspace).order_by(Workspace.created_at)))
    return [
        WorkspaceAccess(
            workspace=workspace,
            membership=membership_for(session, workspace_id=workspace.id, user_id=user.id),
        )
        for workspace in workspaces
    ]


def resolve_access(
    session: Session, user: User, workspace_id: str | None
) -> WorkspaceAccess | None:
    """按会话记住的产品线解析；失效则退回第一条有效归属。"""
    if workspace_id:
        workspace = session.get(Workspace, workspace_id)
        if workspace is not None:
            membership = membership_for(session, workspace_id=workspace.id, user_id=user.id)
            if (membership and membership.is_active) or user.is_platform_admin:
                return WorkspaceAccess(workspace=workspace, membership=membership)
    entries = active_access(session, user)
    if entries:
        return entries[0]
    if user.is_platform_admin:
        # 平台管理员刚开通完就进来时，自己可能还不是任何一条线的成员。
        workspace = session.get(Workspace, user.workspace_id)
        if workspace is not None:
            return WorkspaceAccess(workspace=workspace, membership=None)
    return None


def mirror_primary(session: Session, user: User) -> None:
    """把最早加入的那条线写回 User 的镜像字段。

    镜像只为旧查询和列表展示服务；权限永远查 membership，
    所以这里算错也不会导致越权，最多让人在成员列表里看到自己不是管理员。
    """
    first = session.execute(
        select(Membership)
        .where(Membership.user_id == user.id, Membership.is_active.is_(True))
        .order_by(Membership.created_at)
        .limit(1)
    ).scalar_one_or_none()
    if first is None:
        return
    user.workspace_id = first.workspace_id
    user.role = first.role


def deactivate_account_sessions(session: Session, user_id: str) -> None:
    from app.models import AuthSession

    for record in session.scalars(select(AuthSession).where(AuthSession.user_id == user_id)):
        session.delete(record)


def workspace_stats(session: Session, workspace_id: str) -> dict:
    """一条产品线的规模。给平台视图用，只算数不读正文。"""
    member_count = session.scalar(
        select(func.count())
        .select_from(Membership)
        .where(Membership.workspace_id == workspace_id, Membership.is_active.is_(True))
    )
    batch_count = session.scalar(
        select(func.count()).select_from(Batch).where(Batch.workspace_id == workspace_id)
    )
    unit_count = session.scalar(
        select(func.count())
        .select_from(KnowledgeUnit)
        .join(Batch, Batch.id == KnowledgeUnit.batch_id)
        .where(Batch.workspace_id == workspace_id)
    )
    open_issues = session.scalar(
        select(func.count())
        .select_from(QualityIssue)
        .join(Batch, Batch.id == QualityIssue.batch_id)
        .where(Batch.workspace_id == workspace_id, QualityIssue.status == "open")
    )
    last_delivery = session.scalar(
        select(func.max(Delivery.created_at))
        .select_from(Delivery)
        .join(Batch, Batch.id == Delivery.batch_id)
        .where(Batch.workspace_id == workspace_id)
    )
    owners = session.scalars(
        select(User.name)
        .join(Membership, Membership.user_id == User.id)
        .where(
            Membership.workspace_id == workspace_id,
            Membership.role == ROLE_OWNER,
            Membership.is_active.is_(True),
        )
        .order_by(User.created_at)
    )
    return {
        "member_count": int(member_count or 0),
        "batch_count": int(batch_count or 0),
        "unit_count": int(unit_count or 0),
        "open_issues": int(open_issues or 0),
        "last_delivery_at": last_delivery,
        "owners": list(owners),
    }


def create_workspace(
    session: Session,
    *,
    name: str,
    description: str,
    actor: User,
) -> Workspace:
    slug = unique_slug(session, slugify(name))
    workspace = Workspace(
        name=name.strip()[:120],
        slug=slug,
        description=description.strip()[:1000],
        created_by=actor.id,
    )
    session.add(workspace)
    session.flush()
    return workspace


def require_workspace(session: Session, workspace_id: str) -> Workspace:
    workspace = session.get(Workspace, workspace_id)
    if workspace is None:
        raise WorkspaceNotFound("产品线不存在或已被删除")
    return workspace
