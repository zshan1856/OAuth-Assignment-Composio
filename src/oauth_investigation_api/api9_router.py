"""HTTP route for API 9 — complete or dismiss a pending review."""

from uuid import UUID

from fastapi import APIRouter, Header, Request
from starlette.concurrency import run_in_threadpool

from .api9_models import ReviewResponseRequest
from .capabilities import workspace_capability
from .api9_repository import (
    Api9Repository,
    ReviewAlreadyResolvedError,
    ReviewForbiddenError,
    ReviewIdempotencyConflictError,
    ReviewNotFoundError,
    ReviewValidationError,
)
from .errors import ApiError, INTERNAL_ERROR, VALIDATION_ERROR

router = APIRouter()


def _api_error(status_code: int, code: str, message: str) -> ApiError:
    return ApiError(
        status_code=status_code,
        code=code,
        message=message,
        retryable=False,
    )


@router.post(
    "/api/v1/investigations/{investigation_id}/reviews/{review_id}/response",
    status_code=200,
)
async def respond_to_review(
    investigation_id: UUID,
    review_id: UUID,
    body: ReviewResponseRequest,
    request: Request,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
):
    """Persist a validated review completion or dismissal through the DB function."""
    if not idempotency_key.strip():
        raise _api_error(
            VALIDATION_ERROR.status_code,
            VALIDATION_ERROR.code,
            VALIDATION_ERROR.message,
        )

    settings = request.app.state.settings
    if not settings.database_url:
        # API 9's approved status matrix intentionally has no 503 mapping.
        raise _api_error(
            INTERNAL_ERROR.status_code,
            INTERNAL_ERROR.code,
            INTERNAL_ERROR.message,
        )

    repository = Api9Repository(
        settings.database_url,
        capability_hash=workspace_capability(request),
        connect_timeout_seconds=settings.database_connect_timeout_seconds,
        statement_timeout_ms=settings.database_statement_timeout_ms,
    )
    try:
        return await run_in_threadpool(
            repository.respond_to_review,
            investigation_id,
            review_id,
            body,
            idempotency_key,
        )
    except ReviewValidationError:
        raise _api_error(
            VALIDATION_ERROR.status_code,
            VALIDATION_ERROR.code,
            VALIDATION_ERROR.message,
        ) from None
    except ReviewIdempotencyConflictError:
        raise _api_error(
            409,
            "idempotency_conflict",
            "The idempotency key was already used for a different request.",
        ) from None
    except ReviewAlreadyResolvedError:
        raise _api_error(
            409,
            "review_already_resolved",
            "This review has already been resolved.",
        ) from None
    except ReviewNotFoundError:
        raise _api_error(
            404,
            "review_not_found",
            "Review not found.",
        ) from None
    except ReviewForbiddenError:
        raise _api_error(
            403,
            "forbidden",
            "The caller is not authorized to perform this operation.",
        ) from None
