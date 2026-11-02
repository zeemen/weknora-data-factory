"""账号、工作区与会话的业务逻辑。"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import AuthSession, Batch, Membership, User, Workspace, utcnow
from app.security import (
    generate_token,
    hash_password,
    hash_token,
    normalize_email,
    validate_email,
    validate_password,
    verify_password,
)
from app.services.seeding import seed_demo_workspace
from app.services.tenancy import ensure_membership, mirror_primary

DEMO_EMAIL = "demo@zhishi.local"
DEMO_PASSWORD = "zhishi-demo-2026"


class EmailTakenError(ValueError):
    pass


def _as_utc(value: datetime) -> datetime:
    """SQLite 取回的 datetime 不带时区，比较前统一补成 UTC。"""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _unique_slug(session: Session, base: str) -> str:
    slug = base
    suffix = 1
    while session.scalar(select(Workspace.id).where(Workspace.slug == slug)):
        suffix += 1
        slug = f"{base}-{suffix}"
    return slug


def _create_user(
    session: Session,
    *,
    workspace_id: str,
    email: str,
    name: str,
    password: str,
    role: str,
    is_demo: bool = False,
    is_platform_admin: bool = False,
) -> User:
    salt, digest = hash_password(password)
    user = User(
        workspace_id=workspace_id,
        email=email,
        name=name,
        role=role,
        password_salt=salt,
        password_hash=digest,
        is_demo=is_demo,
        is_platform_admin=is_platform_admin,
    )
    session.add(user)
    session.flush()
    # 账号一建出来就在某条产品线上：没有成员资格的人登进来会是一片空白。
    ensure_membership(
        session, workspace_id=workspace_id, user_id=user.id, role=role
    )
    return user


def register_account(
    session: Session, *, email: str, password: str, workspace_name: str, name: str | None
) -> tuple[Workspace, User]:
    normalized = validate_email(email)
    validate_password(password)
    if session.scalar(select(User.id).where(User.email == normalized)):
        raise EmailTakenError("该邮箱已注册，请直接登录")

    workspace = Workspace(
        name=workspace_name.strip()[:120] or "我的工作区",
        slug=_unique_slug(session, "ws-" + secrets.token_hex(4)),
    )
    session.add(workspace)
    session.flush()
    user = _create_user(
        session,
        workspace_id=workspace.id,
        email=normalized,
        name=(name or normalized.split("@")[0]).strip()[:80],
        password=password,
        role="owner",
    )
    session.commit()
    return workspace, user


def authenticate(session: Session, email: str, password: str) -> User | None:
    user = session.scalar(select(User).where(User.email == normalize_email(email)))
    if not user:
        return None
    if not verify_password(password, user.password_salt, user.password_hash):
        return None
    user.last_login_at = utcnow()
    session.commit()
    return user


def issue_session(
    session: Session, user: User, ttl_hours: int, workspace_id: str | None = None
) -> str:
    """签发会话，并记住这次站在哪条产品线上。

    不记的话，多线账号每次打开页面都会掉回最早加入的那条线 ——
    人明明在旅伴线干活，刷新一下就跳回教育线，很容易在错的地方建批次。
    """
    token = generate_token()
    session.add(
        AuthSession(
            user_id=user.id,
            workspace_id=workspace_id,
            token_hash=hash_token(token),
            expires_at=utcnow() + timedelta(hours=ttl_hours),
        )
    )
    session.commit()
    return token


def resolve_session(session: Session, token: str) -> User | None:
    record = resolve_session_record(session, token)
    return session.get(User, record.user_id) if record else None


def resolve_session_record(session: Session, token: str) -> AuthSession | None:
    """登录记录本身也要用：它记着这次会话站在哪条产品线上。"""
    if not token:
        return None
    record = session.scalar(
        select(AuthSession).where(AuthSession.token_hash == hash_token(token))
    )
    if not record:
        return None
    if _as_utc(record.expires_at) <= utcnow():
        session.delete(record)
        session.commit()
        return None
    return record


def revoke_session(session: Session, token: str) -> None:
    record = session.scalar(
        select(AuthSession).where(AuthSession.token_hash == hash_token(token))
    )
    if record:
        session.delete(record)
        session.commit()


def purge_expired_sessions(session: Session) -> int:
    stale = list(session.scalars(select(AuthSession).where(AuthSession.expires_at <= utcnow())))
    for record in stale:
        session.delete(record)
    if stale:
        session.commit()
    return len(stale)


def bootstrap(session_factory: sessionmaker, settings: Settings) -> Workspace:
    """保证至少存在一个可登录账号；演示账号单独占一个工作区，避免污染真实数据。"""
    demo_workspace_id = ""
    with session_factory() as session:
        workspace = session.scalar(select(Workspace).where(Workspace.slug == "demo"))
        if workspace is None:
            workspace = Workspace(name=settings.bootstrap_workspace_name, slug="demo")
            session.add(workspace)
            session.flush()

        owner_email = normalize_email(settings.bootstrap_email)
        if not session.scalar(select(User.id).where(User.email == owner_email)):
            _create_user(
                session,
                workspace_id=workspace.id,
                email=owner_email,
                name=settings.bootstrap_user_name,
                password=settings.bootstrap_password,
                role="owner",
                # 装机账号就是平台运营方：负责开通各条 Agent 产品线。
                is_platform_admin=True,
            )
        else:
            owner = session.scalar(select(User).where(User.email == owner_email))
            if owner is not None and not owner.is_platform_admin:
                owner.is_platform_admin = True

        if settings.demo_login_enabled:
            demo_workspace = session.scalar(select(Workspace).where(Workspace.slug == "demo-lab"))
            if demo_workspace is None:
                demo_workspace = Workspace(name="演示工作区", slug="demo-lab")
                session.add(demo_workspace)
                session.flush()
            if not session.scalar(select(User.id).where(User.email == DEMO_EMAIL)):
                _create_user(
                    session,
                    workspace_id=demo_workspace.id,
                    email=DEMO_EMAIL,
                    name="演示账号",
                    password=DEMO_PASSWORD,
                    role="owner",
                    is_demo=True,
                )
            else:
                # 演示账号由产品托管，始终固定在演示工作区，不受历史初始化顺序影响。
                # 它独占这个工作区，所以给管理员角色，避免演示路径上出现点不动的按钮。
                demo_user = session.scalar(select(User).where(User.email == DEMO_EMAIL))
                if demo_user:
                    if demo_user.workspace_id != demo_workspace.id:
                        demo_user.workspace_id = demo_workspace.id
                    if demo_user.role != "owner":
                        demo_user.role = "owner"
            demo_workspace_id = demo_workspace.id

        # 旧版本只有 owner / member 两种角色，member 统一升级为「编辑」，
        # 否则升级后老成员会突然失去全部写权限。
        session.execute(update(User).where(User.role == "member").values(role="editor"))

        # 旧版本只有 owner / member 两种角色，member 统一升级为「编辑」，
        # 否则升级后老成员会突然失去全部写权限。
        session.execute(update(User).where(User.role == "member").values(role="editor"))

        # 升级前创建的批次没有归属，统一收到最早的工作区，避免“数据消失”。
        session.execute(
            update(Batch).where(Batch.workspace_id.is_(None)).values(workspace_id=workspace.id)
        )

        # 老库里的账号是「一个账号一个工作区」，这里补出对应的成员资格行。
        # 不补的话升级后所有人都会看到「不属于任何产品线」，登录即空白。
        known = set(session.scalars(select(Membership.user_id)))
        for legacy in session.scalars(select(User).where(User.id.notin_(known))):
            if not legacy.workspace_id:
                continue
            ensure_membership(
                session,
                workspace_id=legacy.workspace_id,
                user_id=legacy.id,
                role=legacy.role or "viewer",
                activate=legacy.is_active,
            )
            mirror_primary(session, legacy)

        session.commit()
        session.refresh(workspace)

    if demo_workspace_id:
        seed_demo_workspace(session_factory, settings, demo_workspace_id)

    return workspace
