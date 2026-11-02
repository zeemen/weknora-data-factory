from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.schemas import AuthResponse, LoginRequest, RegisterRequest, WorkspaceSwitchRequest
from app.security import WeakCredentialError, normalize_email
from app.services.accounts import (
    DEMO_EMAIL,
    EmailTakenError,
    authenticate,
    register_account,
    resolve_session_record,
)
from app.services.tenancy import resolve_access

from .auth_payload import auth_payload, principal_for
from .cookies import clear_session, start_session
from .deps import Principal, extract_token, get_principal

router = APIRouter(tags=["auth"])


@router.post("/auth/register", response_model=AuthResponse, status_code=201)
def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    session: Session = Depends(get_db),
) -> dict:
    try:
        _, user = register_account(
            session,
            email=payload.email,
            password=payload.password,
            workspace_name=payload.workspace_name,
            name=payload.name,
        )
    except EmailTakenError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except WeakCredentialError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    principal = principal_for(session, user)
    start_session(request, response, session, user, principal.workspace_id)
    return auth_payload(request, principal, session)


@router.post("/auth/login", response_model=AuthResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: Session = Depends(get_db),
) -> dict:
    user = authenticate(session, payload.email, payload.password)
    if not user:
        raise HTTPException(status_code=401, detail="邮箱或密码不正确")
    if not user.is_active:
        raise HTTPException(status_code=401, detail="账号已被停用，请联系产品线管理员")
    principal = principal_for(session, user)
    start_session(request, response, session, user, principal.workspace_id)
    return auth_payload(request, principal, session)


@router.post("/auth/demo", response_model=AuthResponse)
def demo_login(
    request: Request, response: Response, session: Session = Depends(get_db)
) -> dict:
    if not request.app.state.settings.demo_login_enabled:
        raise HTTPException(status_code=403, detail="当前环境未开演示登录")
    user = session.scalar(select(User).where(User.email == normalize_email(DEMO_EMAIL)))
    if not user or not user.is_active:
        raise HTTPException(status_code=503, detail="演示账号尚未初始化，请使用注册或管理员账号登录")
    principal = principal_for(session, user)
    start_session(request, response, session, user, principal.workspace_id)
    return auth_payload(request, principal, session)


@router.post("/auth/workspace", response_model=AuthResponse)
def switch_workspace(
    payload: WorkspaceSwitchRequest,
    request: Request,
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> dict:
    """切换当前所在的 Agent 产品线。

    只改会话记录里那一列，不重新登录：切一次就要重输密码，人很快就会
    把两条线的资料混在一个标签页里看。
    """
    access = resolve_access(session, principal.user, payload.workspace_id)
    if access is None or access.workspace.id != payload.workspace_id:
        raise HTTPException(status_code=404, detail="你不在该 Agent 产品线中，无法切换")
    record = resolve_session_record(session, extract_token(request))
    if record is not None:
        record.workspace_id = access.workspace.id
        session.commit()
    return auth_payload(request, principal_for(session, principal.user, access.workspace.id), session)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response, session: Session = Depends(get_db)) -> None:
    clear_session(request, response, session, extract_token(request))


@router.get("/auth/me", response_model=AuthResponse)
def me(
    request: Request,
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> dict:
    return auth_payload(request, principal, session)
