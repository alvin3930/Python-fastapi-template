from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class StrictSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class RegisterRequest(StrictSchema):
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)
    display_name: str | None = Field(default=None, min_length=1, max_length=120)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().casefold()

    @field_validator("password")
    @classmethod
    def password_byte_limit(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 1024:
            raise ValueError("Password must not exceed 1024 UTF-8 bytes")
        return value

    @field_validator("display_name")
    @classmethod
    def clean_display_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        result = value.strip()
        return result or None


class LoginRequest(StrictSchema):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().casefold()


class TokenRequest(StrictSchema):
    token: str = Field(min_length=32, max_length=512)


class PasswordResetConfirmRequest(TokenRequest):
    new_password: str = Field(min_length=12, max_length=128)

    @field_validator("new_password")
    @classmethod
    def password_byte_limit(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 1024:
            raise ValueError("Password must not exceed 1024 UTF-8 bytes")
        return value


class EmailRequest(StrictSchema):
    email: EmailStr

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().casefold()


class ChangePasswordRequest(StrictSchema):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)

    @field_validator("new_password")
    @classmethod
    def password_byte_limit(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 1024:
            raise ValueError("Password must not exceed 1024 UTF-8 bytes")
        return value


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    email: EmailStr
    display_name: str | None
    is_active: bool
    email_verified_at: datetime | None
    created_at: datetime


class RegistrationResponse(StrictSchema):
    message: str
    verification_required: bool
    development_verification_url: str | None = None


class ResendVerificationResponse(StrictSchema):
    message: str
    development_verification_url: str | None = None


class AuthSessionResponse(StrictSchema):
    id: UUID
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None
    user_agent: str | None
    is_current: bool


class AuthSessionListResponse(StrictSchema):
    sessions: list[AuthSessionResponse]


class LoginResponse(StrictSchema):
    user: UserResponse
    token_type: str = "cookie"
    access_expires_in: int
    csrf_token: str
    access_token: str | None = None


class RefreshResponse(StrictSchema):
    token_type: str = "cookie"
    access_expires_in: int
    csrf_token: str
    access_token: str | None = None


class MessageResponse(StrictSchema):
    message: str


class PasswordResetRequestResponse(StrictSchema):
    message: str
    development_reset_url: str | None = None
