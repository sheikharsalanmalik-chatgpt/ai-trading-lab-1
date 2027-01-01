"""Signed identity assertions for scoped Lab approvals.

HMAC is a local/reference verifier. A production identity provider should issue
signed assertions and the application should verify them with asymmetric keys
or the provider's maintained OIDC/JWT validation library. Never expose token
issuance to ordinary application callers.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
from typing import Callable, Protocol
import uuid


def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class VerifiedPrincipal:
    subject: str
    issuer: str
    audience: str
    auth_method: str
    assertion_id: str
    issued_at_utc: str
    expires_at_utc: str
    scopes: tuple[str, ...]


class IdentityVerifier(Protocol):
    def verify(self, token: str, *, required_scope: str) -> VerifiedPrincipal: ...


class HMACIdentityVerifier:
    """Reference signed-assertion verifier; signing secret is a trusted IdP boundary."""

    def __init__(
        self,
        secret: bytes,
        *,
        issuer: str,
        audience: str,
        clock: Callable[[], datetime] = _utc_now,
        clock_skew_seconds: int = 30,
        max_lifetime_seconds: int = 3600,
    ) -> None:
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("identity signing secret must be at least 32 bytes")
        if not isinstance(issuer, str) or not issuer.strip():
            raise ValueError("issuer is required")
        if not isinstance(audience, str) or not audience.strip():
            raise ValueError("audience is required")
        if not isinstance(clock_skew_seconds, int) or isinstance(clock_skew_seconds, bool) or clock_skew_seconds < 0:
            raise ValueError("clock_skew_seconds must be a non-negative integer")
        if not isinstance(max_lifetime_seconds, int) or isinstance(max_lifetime_seconds, bool) or max_lifetime_seconds < 1:
            raise ValueError("max_lifetime_seconds must be positive")
        self._secret = secret
        self.issuer = issuer
        self.audience = audience
        self.clock = clock
        self.clock_skew_seconds = clock_skew_seconds
        self.max_lifetime_seconds = max_lifetime_seconds

    def issue_token(
        self,
        *,
        subject: str,
        scopes: tuple[str, ...] | list[str],
        lifetime_seconds: int = 300,
        auth_method: str = "trusted-identity-provider",
    ) -> str:
        """Trusted-issuer helper. Do not expose this method to ordinary app users."""
        if not isinstance(subject, str) or not subject.strip():
            raise ValueError("subject is required")
        if not isinstance(scopes, (tuple, list)) or not scopes or any(
            not isinstance(scope, str) or not scope.strip() for scope in scopes
        ):
            raise ValueError("at least one non-empty scope is required")
        if not isinstance(auth_method, str) or not auth_method.strip():
            raise ValueError("auth_method is required")
        if not isinstance(lifetime_seconds, int) or isinstance(lifetime_seconds, bool) or not 1 <= lifetime_seconds <= self.max_lifetime_seconds:
            raise ValueError("token lifetime exceeds configured bounds")
        now = self.clock()
        if now.tzinfo is None or now.utcoffset() != timedelta(0):
            raise ValueError("identity clock must return an explicitly UTC datetime")
        issued = int(now.timestamp())
        payload = {
            "iss": self.issuer,
            "aud": self.audience,
            "sub": subject,
            "iat": issued,
            "exp": issued + lifetime_seconds,
            "jti": str(uuid.uuid4()),
            "scopes": sorted(set(scopes)),
            "auth_method": auth_method,
        }
        encoded = _encode(_canonical(payload))
        signature = _encode(hmac.new(self._secret, encoded.encode("ascii"), hashlib.sha256).digest())
        return encoded + "." + signature

    def verify(self, token: str, *, required_scope: str) -> VerifiedPrincipal:
        if not isinstance(token, str) or token.count(".") != 1:
            raise PermissionError("identity assertion is malformed")
        if not isinstance(required_scope, str) or not required_scope.strip():
            raise ValueError("required_scope is required")
        encoded, supplied_signature = token.split(".", 1)
        try:
            payload = json.loads(_decode(encoded))
            signature = _decode(supplied_signature)
        except Exception as exc:
            raise PermissionError("identity assertion encoding is invalid") from exc
        if not isinstance(payload, dict):
            raise PermissionError("identity assertion payload must be an object")
        expected = hmac.new(self._secret, encoded.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(signature, expected):
            raise PermissionError("identity assertion signature is invalid")
        if payload.get("iss") != self.issuer or payload.get("aud") != self.audience:
            raise PermissionError("identity assertion issuer or audience is invalid")
        subject = payload.get("sub")
        auth_method = payload.get("auth_method")
        assertion_id = payload.get("jti")
        issued = payload.get("iat")
        expires = payload.get("exp")
        scopes = payload.get("scopes")
        if not all(isinstance(x, str) and x.strip() for x in (subject, auth_method, assertion_id)):
            raise PermissionError("identity assertion identity fields are invalid")
        if (
            not isinstance(issued, int) or isinstance(issued, bool)
            or not isinstance(expires, int) or isinstance(expires, bool)
            or expires <= issued
            or expires - issued > self.max_lifetime_seconds
        ):
            raise PermissionError("identity assertion time claims are invalid")
        if not isinstance(scopes, list) or any(not isinstance(x, str) or not x.strip() for x in scopes):
            raise PermissionError("identity assertion scopes are invalid")
        now = self.clock()
        if now.tzinfo is None or now.utcoffset() != timedelta(0):
            raise ValueError("identity clock must return an explicitly UTC datetime")
        now_epoch = now.timestamp()
        if issued > now_epoch + self.clock_skew_seconds or expires <= now_epoch:
            raise PermissionError("identity assertion is expired or not yet valid")
        if required_scope not in scopes:
            raise PermissionError("identity assertion lacks the required approval scope")
        return VerifiedPrincipal(
            subject=subject,
            issuer=self.issuer,
            audience=self.audience,
            auth_method=auth_method,
            assertion_id=assertion_id,
            issued_at_utc=datetime.fromtimestamp(issued, timezone.utc).isoformat().replace("+00:00", "Z"),
            expires_at_utc=datetime.fromtimestamp(expires, timezone.utc).isoformat().replace("+00:00", "Z"),
            scopes=tuple(sorted(set(scopes))),
        )
