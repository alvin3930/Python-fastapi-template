"""Application-level account and session use cases."""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from uuid import uuid4

from argon2 import PasswordHasher
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.database.entities.auth_session import AuthSession
from app.database.entities.auth_token import AuthToken
from app.database.entities.password_credential import PasswordCredential
from app.database.entities.user import User
from app.security.passwords import (
    hash_password,
    password_needs_rehash,
    validate_password_policy,
    verify_password,
)
from app.security.tokens import hash_opaque_token, issue_access_token, opaque_token
from app.services.email.service import EmailService
from utils.logger import log_event


class AuthenticationError(Exception):
    """Credentials, account state, or token did not pass authentication policy."""


@dataclass(frozen=True, slots=True)
class IssuedSession:
    access_token: str
    refresh_token: str
    csrf_token: str
    expires_in: int


@dataclass(frozen=True, slots=True)
class RegistrationResult:
    created: bool
    development_verification_url: str | None = None


@dataclass(frozen=True, slots=True)
class RecoveryResult:
    development_reset_url: str | None = None


@dataclass(frozen=True, slots=True)
class VerificationDeliveryResult:
    development_verification_url: str | None = None


class AuthService:
    __slots__ = ("_session", "_settings", "_email")

    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self._session = session
        self._settings = settings
        self._email = EmailService(settings)

    @staticmethod
    def normalize_email(email: str) -> str:
        return email.strip().casefold()

    async def register(
        self, *, email: str, password: str, display_name: str | None
    ) -> RegistrationResult:
        normalized_email = self.normalize_email(email)
        existing = await self._session.scalar(select(User.id).where(User.email == normalized_email))
        if existing is not None:
            # Keep response shape and password-hashing cost similar for existing addresses.
            await verify_password(password, await _dummy_password_hash())
            return RegistrationResult(created=False)

        password_hash = await hash_password(password)
        user = User(
            email=normalized_email,
            display_name=(display_name.strip() or None) if display_name else None,
        )
        self._session.add(user)
        self._session.add(
            PasswordCredential(
                user=user,
                password_hash=password_hash,
                password_changed_at=datetime.now(UTC),
            )
        )
        verification_url = None
        raw_token: str | None = None
        if self._settings.require_email_verification:
            raw_token = opaque_token()
            now = datetime.now(UTC)
            self._session.add(
                AuthToken(
                    user=user,
                    purpose="email_verification",
                    token_hash=hash_opaque_token(raw_token),
                    created_at=now,
                    expires_at=now
                    + timedelta(seconds=self._settings.email_verification_ttl_seconds),
                )
            )
        try:
            await self._session.flush()
            if raw_token is not None and self._settings.smtp_host:
                self._session.add(self._email.enqueue_verification(normalized_email, raw_token))
            await self._session.commit()
        except IntegrityError:
            await self._session.rollback()
            return RegistrationResult(created=False)
        if raw_token is not None and not self._settings.smtp_host:
            if self._settings.environment in {"development", "test"}:
                verification_url = self._email.verification_url(raw_token)
        log_event("auth.registration.created", tag="AUTH", attributes={"user_id": str(user.id)})
        return RegistrationResult(created=True, development_verification_url=verification_url)

    async def verify_email(self, raw_token: str) -> User:
        token_hash = hash_opaque_token(raw_token)
        now = datetime.now(UTC)
        token_id = await self._session.scalar(
            select(AuthToken.id).where(
                AuthToken.token_hash == token_hash,
                AuthToken.purpose == "email_verification",
                AuthToken.used_at.is_(None),
                AuthToken.expires_at > now,
            )
        )
        if token_id is None:
            raise AuthenticationError("Verification link is invalid or expired")
        claimed = await self._session.execute(
            update(AuthToken)
            .where(
                AuthToken.id == token_id,
                AuthToken.used_at.is_(None),
                AuthToken.expires_at > now,
            )
            .values(used_at=now)
        )
        if claimed.rowcount != 1:
            raise AuthenticationError("Verification link is invalid or expired")
        token = await self._session.get(AuthToken, token_id)
        if token is None:
            raise AuthenticationError("Verification link is invalid or expired")
        user = await self._session.get(User, token.user_id)
        if user is None or not user.is_active:
            raise AuthenticationError("Verification link is invalid or expired")
        user.email_verified_at = now
        # Invalidate all outstanding verification links for this account.
        await self._session.execute(
            update(AuthToken)
            .where(
                AuthToken.user_id == user.id,
                AuthToken.purpose == "email_verification",
                AuthToken.used_at.is_(None),
            )
            .values(used_at=now)
        )
        await self._session.commit()
        log_event("auth.email.verified", tag="AUTH", attributes={"user_id": str(user.id)})
        return user

    async def resend_verification(self, email: str) -> VerificationDeliveryResult:
        if not self._settings.require_email_verification:
            return VerificationDeliveryResult()
        normalized_email = self.normalize_email(email)
        user = await self._session.scalar(
            select(User)
            .where(User.email == normalized_email, User.is_active.is_(True))
            .with_for_update()
        )
        if user is None or user.email_verified_at is not None:
            return VerificationDeliveryResult()
        raw_token = opaque_token()
        now = datetime.now(UTC)
        await self._session.execute(
            update(AuthToken)
            .where(
                AuthToken.user_id == user.id,
                AuthToken.purpose == "email_verification",
                AuthToken.used_at.is_(None),
            )
            .values(used_at=now)
        )
        self._session.add(
            AuthToken(
                user_id=user.id,
                purpose="email_verification",
                token_hash=hash_opaque_token(raw_token),
                created_at=now,
                expires_at=now + timedelta(seconds=self._settings.email_verification_ttl_seconds),
            )
        )
        url = None
        if self._settings.smtp_host:
            self._session.add(self._email.enqueue_verification(user.email, raw_token))
        elif self._settings.environment in {"development", "test"}:
            url = self._email.verification_url(raw_token)
        await self._session.commit()
        return VerificationDeliveryResult(development_verification_url=url)

    async def login(
        self, *, email: str, password: str, ip_hash: str | None, user_agent: str | None
    ) -> tuple[User, IssuedSession]:
        normalized_email = self.normalize_email(email)
        row = (
            await self._session.execute(
                select(User, PasswordCredential)
                .join(PasswordCredential, PasswordCredential.user_id == User.id)
                .where(User.email == normalized_email)
            )
        ).first()
        if row is None:
            # Perform a fixed Argon2 verification to reduce account-enumeration timing.
            dummy_hash = await _dummy_password_hash()
            await verify_password(password, dummy_hash)
            raise AuthenticationError("Email or password is incorrect")
        user, credential = row
        if not await verify_password(password, credential.password_hash):
            raise AuthenticationError("Email or password is incorrect")
        if not user.is_active:
            raise AuthenticationError("This account is disabled")
        if self._settings.require_email_verification and user.email_verified_at is None:
            raise AuthenticationError("Verify your email address before signing in")
        if await password_needs_rehash(credential.password_hash):
            credential.password_hash = await hash_password(password)
            credential.password_changed_at = datetime.now(UTC)
        issued = await self._create_session(user, ip_hash=ip_hash, user_agent=user_agent)
        await self._session.commit()
        log_event("auth.login.succeeded", tag="AUTH", attributes={"user_id": str(user.id)})
        return user, issued

    async def refresh(
        self, raw_refresh_token: str, *, ip_hash: str | None, user_agent: str | None
    ) -> tuple[User, IssuedSession]:
        token_hash = hash_opaque_token(raw_refresh_token)
        now = datetime.now(UTC)
        session = await self._session.scalar(
            select(AuthSession)
            .where(AuthSession.refresh_token_hash == token_hash)
            .with_for_update()
        )
        if session is None:
            raise AuthenticationError("Refresh session is invalid or expired")
        if session.revoked_at is not None:
            # Reuse of a rotated token indicates theft: revoke the whole token family.
            await self._session.execute(
                update(AuthSession)
                .where(AuthSession.family_id == session.family_id, AuthSession.revoked_at.is_(None))
                .values(revoked_at=now)
            )
            await self._session.commit()
            log_event(
                "auth.refresh.reuse_detected",
                level="WARNING",
                tag="AUTH",
                attributes={"family_id": str(session.family_id)},
            )
            raise AuthenticationError("Refresh session is invalid or expired")
        expires_at = session.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at <= now:
            session.revoked_at = now
            await self._session.commit()
            raise AuthenticationError("Refresh session is invalid or expired")
        user = await self._session.get(User, session.user_id)
        if (
            user is None
            or not user.is_active
            or (self._settings.require_email_verification and user.email_verified_at is None)
        ):
            session.revoked_at = now
            await self._session.commit()
            raise AuthenticationError("Refresh session is invalid or expired")

        new_raw_token = opaque_token()
        new_session = AuthSession(
            user_id=user.id,
            family_id=session.family_id,
            refresh_token_hash=hash_opaque_token(new_raw_token),
            created_at=now,
            expires_at=now + timedelta(seconds=self._settings.refresh_token_ttl_seconds),
            ip_hash=ip_hash,
            user_agent=(user_agent or "")[:512] or None,
        )
        self._session.add(new_session)
        await self._session.flush()
        session.revoked_at = now
        session.last_used_at = now
        session.replaced_by_session_id = new_session.id
        access_token, ttl = issue_access_token(
            self._settings,
            user_id=user.id,
            session_id=new_session.id,
            auth_version=user.auth_version,
        )
        await self._session.commit()
        from app.security.csrf import issue_csrf_token

        return user, IssuedSession(
            access_token, new_raw_token, issue_csrf_token(self._settings), ttl
        )

    async def logout(self, raw_refresh_token: str | None) -> None:
        if not raw_refresh_token:
            return
        now = datetime.now(UTC)
        session = await self._session.scalar(
            select(AuthSession)
            .where(AuthSession.refresh_token_hash == hash_opaque_token(raw_refresh_token))
            .with_for_update()
        )
        if session is not None:
            await self._session.execute(
                update(AuthSession)
                .where(AuthSession.family_id == session.family_id, AuthSession.revoked_at.is_(None))
                .values(revoked_at=now)
            )
            await self._session.commit()

    async def request_password_reset(self, email: str) -> RecoveryResult:
        normalized_email = self.normalize_email(email)
        user = await self._session.scalar(
            select(User)
            .where(User.email == normalized_email, User.is_active.is_(True))
            .with_for_update()
        )
        if user is None:
            return RecoveryResult()
        raw_token = opaque_token()
        now = datetime.now(UTC)
        await self._session.execute(
            update(AuthToken)
            .where(
                AuthToken.user_id == user.id,
                AuthToken.purpose == "password_reset",
                AuthToken.used_at.is_(None),
            )
            .values(used_at=now)
        )
        self._session.add(
            AuthToken(
                user_id=user.id,
                purpose="password_reset",
                token_hash=hash_opaque_token(raw_token),
                created_at=now,
                expires_at=now + timedelta(seconds=self._settings.password_reset_ttl_seconds),
            )
        )
        url = None
        if self._settings.smtp_host:
            self._session.add(self._email.enqueue_password_reset(user.email, raw_token))
        elif self._settings.environment in {"development", "test"}:
            url = self._email.password_reset_url(raw_token)
        await self._session.commit()
        log_event("auth.password_reset.requested", tag="AUTH", attributes={"user_id": str(user.id)})
        return RecoveryResult(development_reset_url=url)

    async def confirm_password_reset(self, *, raw_token: str, new_password: str) -> None:
        validate_password_policy(new_password)
        now = datetime.now(UTC)
        token_id = await self._session.scalar(
            select(AuthToken.id).where(
                AuthToken.token_hash == hash_opaque_token(raw_token),
                AuthToken.purpose == "password_reset",
                AuthToken.used_at.is_(None),
                AuthToken.expires_at > now,
            )
        )
        if token_id is None:
            raise AuthenticationError("Password reset link is invalid or expired")
        claimed = await self._session.execute(
            update(AuthToken)
            .where(
                AuthToken.id == token_id,
                AuthToken.used_at.is_(None),
                AuthToken.expires_at > now,
            )
            .values(used_at=now)
        )
        if claimed.rowcount != 1:
            raise AuthenticationError("Password reset link is invalid or expired")
        token = await self._session.get(AuthToken, token_id)
        if token is None:
            raise AuthenticationError("Password reset link is invalid or expired")
        credential = await self._session.scalar(
            select(PasswordCredential)
            .where(PasswordCredential.user_id == token.user_id)
            .with_for_update()
        )
        user = await self._session.get(User, token.user_id)
        if credential is None or user is None or not user.is_active:
            raise AuthenticationError("Password reset link is invalid or expired")
        if await verify_password(new_password, credential.password_hash):
            raise ValueError("New password must be different from the current password")
        credential.password_hash = await hash_password(new_password)
        credential.password_changed_at = now
        user.auth_version += 1
        await self._session.execute(
            update(AuthToken)
            .where(
                AuthToken.user_id == user.id,
                AuthToken.purpose == "password_reset",
                AuthToken.used_at.is_(None),
            )
            .values(used_at=now)
        )
        await self._session.execute(
            update(AuthSession)
            .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        await self._session.commit()
        log_event("auth.password_reset.completed", tag="AUTH", attributes={"user_id": str(user.id)})

    async def change_password(
        self, *, user: User, current_password: str, new_password: str
    ) -> None:
        credential = await self._session.scalar(
            select(PasswordCredential)
            .where(PasswordCredential.user_id == user.id)
            .with_for_update()
        )
        if credential is None or not await verify_password(
            current_password, credential.password_hash
        ):
            raise AuthenticationError("Current password is incorrect")
        validate_password_policy(new_password)
        if hmac.compare_digest(current_password, new_password):
            raise ValueError("New password must be different from the current password")
        credential.password_hash = await hash_password(new_password)
        credential.password_changed_at = datetime.now(UTC)
        user.auth_version += 1
        await self._session.execute(
            update(AuthSession)
            .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=datetime.now(UTC))
        )
        await self._session.commit()
        log_event("auth.password.changed", tag="AUTH", attributes={"user_id": str(user.id)})

    async def list_active_sessions(self, *, user_id) -> list[AuthSession]:
        now = datetime.now(UTC)
        result = await self._session.scalars(
            select(AuthSession)
            .where(
                AuthSession.user_id == user_id,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > now,
            )
            .order_by(AuthSession.created_at.desc())
        )
        return list(result.all())

    async def revoke_session(self, *, user_id, session_id) -> bool:
        now = datetime.now(UTC)
        target = await self._session.scalar(
            select(AuthSession)
            .where(AuthSession.id == session_id, AuthSession.user_id == user_id)
            .with_for_update()
        )
        if target is None:
            return False
        result = await self._session.execute(
            update(AuthSession)
            .where(AuthSession.family_id == target.family_id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        await self._session.commit()
        revoked_count = int(result.rowcount or 0)
        if revoked_count:
            log_event(
                "auth.session.family_revoked",
                tag="AUTH",
                attributes={"user_id": str(user_id), "session_count": revoked_count},
            )
        return revoked_count > 0

    async def revoke_all_sessions(self, *, user_id) -> int:
        now = datetime.now(UTC)
        user = await self._session.get(User, user_id)
        if user is None:
            return 0
        user.auth_version += 1
        result = await self._session.execute(
            update(AuthSession)
            .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        await self._session.commit()
        count = int(result.rowcount or 0)
        log_event(
            "auth.sessions.revoked_all",
            tag="AUTH",
            attributes={"user_id": str(user_id), "session_count": count},
        )
        return count

    async def user_count(self) -> int:
        from sqlalchemy import func

        return int(await self._session.scalar(select(func.count()).select_from(User)) or 0)

    async def _create_session(
        self, user: User, *, ip_hash: str | None, user_agent: str | None
    ) -> IssuedSession:
        now = datetime.now(UTC)
        raw_refresh = opaque_token()
        row = AuthSession(
            user_id=user.id,
            family_id=uuid4(),
            refresh_token_hash=hash_opaque_token(raw_refresh),
            created_at=now,
            expires_at=now + timedelta(seconds=self._settings.refresh_token_ttl_seconds),
            ip_hash=ip_hash,
            user_agent=(user_agent or "")[:512] or None,
        )
        self._session.add(row)
        await self._session.flush()
        access_token, ttl = issue_access_token(
            self._settings, user_id=user.id, session_id=row.id, auth_version=user.auth_version
        )
        # Cookie/header equality plus a signed MAC is enforced at state-changing endpoints.
        from app.security.csrf import issue_csrf_token

        csrf = issue_csrf_token(self._settings)
        return IssuedSession(access_token, raw_refresh, csrf, ttl)


async def _dummy_password_hash() -> str:
    # Fixed dummy credential for constant-work unknown-account login rejection.
    return await _dummy_hash_async()


async def _dummy_hash_async() -> str:
    import anyio

    return await anyio.to_thread.run_sync(_dummy_hash_sync)


@lru_cache(maxsize=1)
def _dummy_hash_sync() -> str:
    # This hash is never associated with an account and never accepted.
    return PasswordHasher(time_cost=3, memory_cost=65_536, parallelism=2).hash(
        "fixed-dummy-secret-not-a-user-password"
    )
