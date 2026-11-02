from __future__ import annotations

from fastapi import Request, Response
from sqlalchemy.orm import Session

from app.models import User
from app.services.accounts import issue_session, purge_expired_sessions, revoke_session


def start_session(
    request: Request,
    response: Response,
    session: Session,
    user: User,
    workspace_id: str | None = None,
) -> None:
    """登录成功的统一收口：清理过期会话、签发令牌、写 HttpOnly Cookie。"""
    settings = request.app.state.settings
    purge_expired_sessions(session)
    token = issue_session(session, user, settings.session_ttl_hours, workspace_id)
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


def clear_session(request: Request, response: Response, session: Session, token: str) -> None:
    settings = request.app.state.settings
    if token:
        revoke_session(session, token)
    response.delete_cookie(settings.session_cookie_name, path="/")
