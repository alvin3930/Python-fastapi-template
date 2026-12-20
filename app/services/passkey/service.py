from __future__ import annotations


class PasskeyService:
    """Passkey domain operations. WebAuthn challenge/attestation policy is intentionally app-specific."""

    __slots__ = ()

    def status(self) -> tuple[bool, str]:
        return (
            False,
            "Passkey ceremony and credential verification are not configured in this scaffold.",
        )
