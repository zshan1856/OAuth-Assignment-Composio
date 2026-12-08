"""Anonymous capability token parsing and transaction-local DB context."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from typing import Any
from uuid import UUID

from fastapi import Request

from .errors import ApiError

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_WORKSPACE_SCOPE = "workspace"
_GUIDE_SCOPE = "guide"


class InvalidCapability(ValueError):
    """Bearer token is missing, malformed, or not valid base64url."""


def _decode_token(value: str) -> bytes:
    if not isinstance(value, str) or not _TOKEN_RE.fullmatch(value):
        raise InvalidCapability
    try:
        decoded = base64.urlsafe_b64decode(value + "=")
    except (ValueError, base64.binascii.Error):
        raise InvalidCapability from None
    if len(decoded) != 32 or base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii") != value:
        raise InvalidCapability
    return decoded


def token_hash(value: str) -> bytes:
    """Return the SHA-256 lookup fingerprint of a canonical 256-bit bearer."""
    return hashlib.sha256(_decode_token(value)).digest()


def derive_guide_share_token(workspace_token: str, investigation_id: UUID) -> str:
    """Derive the investigation-scoped read-only capability (contract v1)."""
    key = _decode_token(workspace_token)
    message = f"oauth-guide-share:v1:{str(investigation_id).lower()}".encode("utf-8")
    derived = hmac.new(key, message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(derived).rstrip(b"=").decode("ascii")


def _unauthorized() -> ApiError:
    return ApiError(
        status_code=401,
        code="unauthorized",
        message="A valid access capability is required.",
        retryable=False,
    )


def _read_bearer(request: Request) -> str:
    values = request.headers.getlist("authorization")
    if len(values) != 1:
        raise _unauthorized()
    value = values[0]
    if value is None:
        raise _unauthorized()
    scheme, separator, token = value.partition(" ")
    if not separator or scheme.lower() != "bearer" or not token or token.strip() != token:
        raise _unauthorized()
    try:
        _decode_token(token)
    except InvalidCapability:
        raise _unauthorized() from None
    return token


def workspace_bearer(request: Request) -> str:
    """Return the validated raw workspace bearer for API 1 token derivation."""
    return _read_bearer(request)


def workspace_capability(request: Request) -> bytes:
    """FastAPI dependency for management operations."""
    return token_hash(_read_bearer(request))


def guide_capability(request: Request) -> bytes:
    """FastAPI dependency for read-only published-guide operations."""
    return token_hash(_read_bearer(request))


def set_capability_context(connection: Any, capability_hash: bytes, scope: str) -> None:
    """Set transaction-local RLS context after beginning the transaction."""
    if scope not in {_WORKSPACE_SCOPE, _GUIDE_SCOPE} or len(capability_hash) != 32:
        raise ValueError("Invalid capability context.")
    connection.execute(
        "SELECT set_config('oauth.capability_hash', %s, true), "
        "set_config('oauth.capability_scope', %s, true)",
        (capability_hash.hex(), scope),
    )
