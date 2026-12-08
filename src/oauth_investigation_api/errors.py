"""Shared, sanitized public API error envelope foundation."""

from dataclasses import dataclass
from typing import Any


@dataclass
class ApiError(Exception):
    status_code: int
    code: str
    message: str
    retryable: bool = False

    def public_payload(self, request_id: str) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "details": None,
                "retryable": self.retryable,
                "request_id": request_id,
            }
        }


SERVICE_UNAVAILABLE = ApiError(
    status_code=503,
    code="service_unavailable",
    message="The service is temporarily unavailable.",
    retryable=True,
)
INTERNAL_ERROR = ApiError(
    status_code=500,
    code="internal_error",
    message="An unexpected error occurred.",
    retryable=False,
)
VALIDATION_ERROR = ApiError(
    status_code=422,
    code="validation_error",
    message="The request is invalid.",
    retryable=False,
)
IDEMPOTENCY_CONFLICT = ApiError(
    status_code=409,
    code="idempotency_conflict",
    message="The idempotency key was already used for a different request.",
    retryable=False,
)
