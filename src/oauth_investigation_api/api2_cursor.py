"""Integrity-protected opaque keyset cursors for API 2."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
from datetime import datetime
from uuid import UUID


class InvalidCursorError(ValueError):
    """Raised when an API 2 cursor is malformed or fails integrity validation."""


class CursorSigningKeyError(RuntimeError):
    """Raised when cursor signing is requested without a sufficiently strong key."""


_SEGMENT = re.compile(r"^[A-Za-z0-9_-]+$")


def _key_bytes(key: bytes) -> bytes:
    if not isinstance(key, bytes) or len(key) < 32:
        raise CursorSigningKeyError
    return key


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    if not value or not _SEGMENT.fullmatch(value):
        raise InvalidCursorError
    try:
        decoded = base64.urlsafe_b64decode(value + ("=" * (-len(value) % 4)))
    except (ValueError, binascii.Error):
        raise InvalidCursorError from None
    if _b64url_encode(decoded) != value:
        raise InvalidCursorError
    return decoded


def encode_cursor(created_at: datetime, investigation_id: UUID, key: bytes, workspace_hash: bytes | None = None, filter_state: dict | None = None) -> str:
    """Sign the last row's exact descending sort tuple."""
    secret = _key_bytes(key)
    if created_at.tzinfo is None or created_at.utcoffset() is None:
        raise ValueError("Cursor timestamp must be timezone-aware.")
    if workspace_hash is not None and (not isinstance(workspace_hash, bytes) or len(workspace_hash) != 32):
        raise ValueError("Workspace capability hash must be 32 bytes.")
    if filter_state is None:
        filter_state = {"status": None, "q": None}
    if not isinstance(filter_state, dict) or set(filter_state) != {"status", "q"}:
        raise ValueError("Cursor filter state must contain exactly status and q.")
    if any(value is not None and not isinstance(value, str) for value in filter_state.values()):
        raise ValueError("Cursor filter values must be strings or null.")
    payload_value = {
            "v": 3 if workspace_hash is not None else 1,
            "created_at": created_at.isoformat(timespec="microseconds"),
            "investigation_id": str(investigation_id),
        }
    if workspace_hash is not None:
        payload_value["workspace_hash"] = workspace_hash.hex()
        payload_value["filters"] = filter_state
    payload = json.dumps(
        payload_value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    signature = hmac.new(secret, payload, hashlib.sha256).digest()
    return f"{_b64url_encode(payload)}.{_b64url_encode(signature)}"


def decode_cursor(cursor: str, key: bytes, workspace_hash: bytes | None = None, filter_state: dict | None = None) -> tuple[datetime, UUID]:
    """Verify and decode a cursor without accepting non-canonical payloads."""
    secret = _key_bytes(key)
    if not isinstance(cursor, str) or len(cursor) > 2048:
        raise InvalidCursorError
    parts = cursor.split(".")
    if len(parts) != 2:
        raise InvalidCursorError
    payload = _b64url_decode(parts[0])
    supplied_signature = _b64url_decode(parts[1])
    expected_signature = hmac.new(secret, payload, hashlib.sha256).digest()
    if not hmac.compare_digest(supplied_signature, expected_signature):
        raise InvalidCursorError
    try:
        value = json.loads(payload)
        if not isinstance(value, dict):
            raise InvalidCursorError
        expected_keys = {"v", "created_at", "investigation_id"}
        if workspace_hash is not None:
            expected_keys.update({"workspace_hash", "filters"})
        if set(value) != expected_keys:
            raise InvalidCursorError
        expected_version = 3 if workspace_hash is not None else 1
        if type(value["v"]) is not int or value["v"] != expected_version:
            raise InvalidCursorError
        if workspace_hash is not None:
            if len(workspace_hash) != 32 or not isinstance(value["workspace_hash"], str) or not hmac.compare_digest(value["workspace_hash"], workspace_hash.hex()):
                raise InvalidCursorError
            expected_filters = filter_state if filter_state is not None else {"status": None, "q": None}
            if value["filters"] != expected_filters or not isinstance(value["filters"], dict) or set(value["filters"]) != {"status", "q"}:
                raise InvalidCursorError
            if any(item is not None and not isinstance(item, str) for item in value["filters"].values()):
                raise InvalidCursorError
        timestamp_text = value["created_at"]
        identifier_text = value["investigation_id"]
        if not isinstance(timestamp_text, str) or not isinstance(identifier_text, str):
            raise InvalidCursorError
        created_at = datetime.fromisoformat(timestamp_text)
        investigation_id = UUID(identifier_text)
        if created_at.tzinfo is None or created_at.utcoffset() is None:
            raise InvalidCursorError
        if str(investigation_id) != identifier_text:
            raise InvalidCursorError
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        raise InvalidCursorError from None
    return created_at, investigation_id
