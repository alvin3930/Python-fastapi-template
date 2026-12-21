from __future__ import annotations

import hashlib
import hmac
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth.schema import (
    AuthSessionListResponse,
    AuthSessionResponse,
    ChangePasswordRequest,
    EmailRequest,
    LoginRequest,
    LoginResponse,
    MessageResponse,
    PasswordResetConfirmRequest,
    PasswordResetRequestResponse,
    RefreshResponse,
    RegisterRequest,
    RegistrationResponse,
    ResendVerificationResponse,
    TokenRequest,
    UserResponse,
)
from app.config import Settings, get_settings
from app.database.dependencies import get_async_db_session
from app.security.cookies import clear_auth_cookies, set_auth_cookies
from app.security.csrf import validate_csrf_token
from app.security.dependencies import CurrentAuth, CurrentUser
from app.services.auth.rate_limit import get_rate_limiter
from app.services.auth.service import AuthenticationError, AuthService

router = APIRouter()


def _service(session: AsyncSession, settings: Settings) -> AuthService:
    return AuthService(session, settings)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _ip_hash(settings: Settings, address: str) -> str:
    return hmac.new(
        settings.csrf_secret_key.reveal().encode(), address.encode(), hashlib.sha256
    ).hexdigest()


def _rate_limit(
    request: Request, settings: Settings, scope: str, identifier: str, *, limit: int, window: int
) -> None:
    limiter = get_rate_limiter(settings.auth_rate_limit_store_size)
    address = _client_ip(request)
    limiter.enforce(limiter.key(scope, address), limit=limit, window_seconds=window)
    if identifier:
        limiter.enforce(limiter.key(scope, address, identifier), limit=limit, window_seconds=window)


def _require_csrf(request: Request, settings: Settings) -> None:
    cookie = request.cookies.get(settings.auth_cookie_csrf_name)
    header = request.headers.get("X-CSRF-Token")
    if not validate_csrf_token(settings, cookie, header):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF validation failed")


def _set_cookies(response: Response, settings: Settings, issued) -> None:
    set_auth_cookies(
        response,
        settings,
        access_token=issued.access_token,
        refresh_token=issued.refresh_token,
        csrf_token=issued.csrf_token,
    )


def _auth_error(exc: AuthenticationError) -> HTTPException:
    message = str(exc)
    code = (
        status.HTTP_403_FORBIDDEN
        if message
        in {
            "Verify your email address before signing in",
            "This account is disabled",
        }
        else status.HTTP_401_UNAUTHORIZED
    )
    return HTTPException(status_code=code, detail=message)


@router.post("/register", response_model=RegistrationResponse, status_code=status.HTTP_202_ACCEPTED)
async def register(
    payload: RegisterRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_async_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RegistrationResponse:
    _rate_limit(
        request,
        settings,
        "register",
        "",
        limit=settings.auth_registration_limit,
        window=settings.auth_registration_window_seconds,
    )
    try:
        result = await _service(session, settings).register(
            email=str(payload.email), password=payload.password, display_name=payload.display_name
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return RegistrationResponse(
        message="If this address can be registered, verification instructions will be sent.",
        verification_required=settings.require_email_verification,
        development_verification_url=result.development_verification_url,
    )


@router.post("/login", response_model=LoginResponse, response_model_exclude_none=True)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_async_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> LoginResponse:
    _rate_limit(
        request,
        settings,
        "login",
        str(payload.email),
        limit=settings.auth_login_limit,
        window=settings.auth_login_window_seconds,
    )
    try:
        user, issued = await _service(session, settings).login(
            email=str(payload.email),
            password=payload.password,
            ip_hash=_ip_hash(settings, _client_ip(request)),
            user_agent=request.headers.get("user-agent"),
        )
    except AuthenticationError as exc:
        raise _auth_error(exc) from exc
    _set_cookies(response, settings, issued)
    return LoginResponse(
        user=UserResponse.model_validate(user),
        access_expires_in=issued.expires_in,
        csrf_token=issued.csrf_token,
        access_token=issued.access_token if settings.auth_return_bearer_tokens else None,
        token_type="bearer" if settings.auth_return_bearer_tokens else "cookie",
    )


@router.post("/refresh", response_model=RefreshResponse, response_model_exclude_none=True)
async def refresh(
    request: Request,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_async_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RefreshResponse:
    _require_csrf(request, settings)
    _rate_limit(
        request,
        settings,
        "refresh",
        "",
        limit=settings.auth_login_limit,
        window=settings.auth_login_window_seconds,
    )
    raw_token = request.cookies.get(settings.auth_cookie_refresh_name)
    if not raw_token:
        clear_auth_cookies(response, settings)
        raise HTTPException(status_code=401, detail="Refresh session is invalid or expired")
    try:
        user, issued = await _service(session, settings).refresh(
            raw_token,
            ip_hash=_ip_hash(settings, _client_ip(request)),
            user_agent=request.headers.get("user-agent"),
        )
    except AuthenticationError as exc:
        clear_auth_cookies(response, settings)
        raise _auth_error(exc) from exc
    csrf = issued.csrf_token
    _set_cookies(response, settings, issued)
    return RefreshResponse(
        access_expires_in=issued.expires_in,
        csrf_token=csrf,
        access_token=issued.access_token if settings.auth_return_bearer_tokens else None,
        token_type="bearer" if settings.auth_return_bearer_tokens else "cookie",
    )


@router.post("/logout", response_model=MessageResponse)
async def logout(
    request: Request,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_async_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MessageResponse:
    _require_csrf(request, settings)
    await _service(session, settings).logout(request.cookies.get(settings.auth_cookie_refresh_name))
    clear_auth_cookies(response, settings)
    return MessageResponse(message="Signed out")


@router.get("/me", response_model=UserResponse)
async def me(user: CurrentUser) -> UserResponse:
    return UserResponse.model_validate(user)


@router.get("/sessions", response_model=AuthSessionListResponse)
async def list_sessions(
    auth: CurrentAuth,
    session: Annotated[AsyncSession, Depends(get_async_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthSessionListResponse:
    rows = await _service(session, settings).list_active_sessions(user_id=auth.user.id)
    return AuthSessionListResponse(
        sessions=[
            AuthSessionResponse(
                id=row.id,
                created_at=row.created_at,
                expires_at=row.expires_at,
                last_used_at=row.last_used_at,
                user_agent=row.user_agent,
                is_current=row.id == auth.session_id,
            )
            for row in rows
        ]
    )


@router.post("/sessions/{session_id}/revoke", response_model=MessageResponse)
async def revoke_session(
    session_id: UUID,
    request: Request,
    auth: CurrentAuth,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_async_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MessageResponse:
    _require_csrf(request, settings)
    await _service(session, settings).revoke_session(user_id=auth.user.id, session_id=session_id)
    if session_id == auth.session_id:
        clear_auth_cookies(response, settings)
    return MessageResponse(message="Session revoked if it belonged to this account")


@router.post("/sessions/revoke-all", response_model=MessageResponse)
async def revoke_all_sessions(
    request: Request,
    response: Response,
    auth: CurrentAuth,
    session: Annotated[AsyncSession, Depends(get_async_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MessageResponse:
    _require_csrf(request, settings)
    count = await _service(session, settings).revoke_all_sessions(user_id=auth.user.id)
    clear_auth_cookies(response, settings)
    return MessageResponse(message=f"Signed out of {count} active session(s)")


@router.post("/verify-email", response_model=MessageResponse)
async def verify_email(
    payload: TokenRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_async_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MessageResponse:
    _rate_limit(
        request,
        settings,
        "verify-email",
        "",
        limit=settings.auth_recovery_limit,
        window=settings.auth_recovery_window_seconds,
    )
    try:
        await _service(session, settings).verify_email(payload.token)
    except AuthenticationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return MessageResponse(message="Email address verified. You can now sign in.")


@router.post("/resend-verification", response_model=ResendVerificationResponse, status_code=202)
async def resend_verification(
    payload: EmailRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_async_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ResendVerificationResponse:
    _rate_limit(
        request,
        settings,
        "recovery",
        str(payload.email),
        limit=settings.auth_recovery_limit,
        window=settings.auth_recovery_window_seconds,
    )
    result = await _service(session, settings).resend_verification(str(payload.email))
    return ResendVerificationResponse(
        message="If the account requires verification, instructions will be sent.",
        development_verification_url=result.development_verification_url,
    )


@router.post(
    "/password-reset/request", response_model=PasswordResetRequestResponse, status_code=202
)
async def request_password_reset(
    payload: EmailRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_async_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> PasswordResetRequestResponse:
    _rate_limit(
        request,
        settings,
        "recovery",
        str(payload.email),
        limit=settings.auth_recovery_limit,
        window=settings.auth_recovery_window_seconds,
    )
    result = await _service(session, settings).request_password_reset(str(payload.email))
    return PasswordResetRequestResponse(
        message="If an active account exists, password reset instructions will be sent.",
        development_reset_url=result.development_reset_url,
    )


@router.post("/password-reset/confirm", response_model=MessageResponse)
async def confirm_password_reset(
    payload: PasswordResetConfirmRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_async_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MessageResponse:
    _rate_limit(
        request,
        settings,
        "password-reset-confirm",
        "",
        limit=settings.auth_recovery_limit,
        window=settings.auth_recovery_window_seconds,
    )
    try:
        await _service(session, settings).confirm_password_reset(
            raw_token=payload.token, new_password=payload.new_password
        )
    except (AuthenticationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return MessageResponse(message="Password updated. All existing sessions have been signed out.")


@router.post("/password/change", response_model=MessageResponse)
async def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_async_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MessageResponse:
    _require_csrf(request, settings)
    _rate_limit(
        request,
        settings,
        "password-change",
        str(user.id),
        limit=settings.auth_login_limit,
        window=settings.auth_login_window_seconds,
    )
    try:
        await _service(session, settings).change_password(
            user=user,
            current_password=payload.current_password,
            new_password=payload.new_password,
        )
    except (AuthenticationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clear_auth_cookies(response, settings)
    return MessageResponse(message="Password changed. Sign in again with your new password.")
