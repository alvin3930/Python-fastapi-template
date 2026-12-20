from __future__ import annotations


class OAuthService:
    """OAuth provider discovery and authorization policy belong in this service."""

    __slots__ = ()

    def configured_providers(self) -> list[str]:
        # Add validated provider settings/secrets before returning provider names here.
        return []
