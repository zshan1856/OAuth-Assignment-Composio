"""HTTP route for API 10 — explicit same-run resume or fresh retry."""

from uuid import UUID
from fastapi import APIRouter, Header, Request
from starlette.concurrency import run_in_threadpool

from .api10_models import RunRequest
from .capabilities import workspace_capability
from .api10_repository import (
    Api10Repository, InvestigationNotFoundError, RunNotResumableError,
    ActiveRunExistsError, IdempotencyConflictError, Api10ForbiddenError,
    Api10UnavailableError,
)
from .errors import ApiError, SERVICE_UNAVAILABLE, VALIDATION_ERROR

router = APIRouter()


def _error(status: int, code: str, message: str, retryable: bool = False) -> ApiError:
    return ApiError(status_code=status, code=code, message=message, retryable=retryable)


@router.post("/api/v1/investigations/{investigation_id}/runs", status_code=202)
async def create_run(
    investigation_id: UUID,
    body: RunRequest,
    request: Request,
    idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=1, max_length=255),
):
    if not idempotency_key.strip():
        raise _error(422, VALIDATION_ERROR.code, VALIDATION_ERROR.message)
    settings = request.app.state.settings
    if not settings.database_url:
        raise _error(503, SERVICE_UNAVAILABLE.code, SERVICE_UNAVAILABLE.message, True)
    repository = Api10Repository(
        settings.database_url,
        capability_hash=workspace_capability(request),
        connect_timeout_seconds=settings.database_connect_timeout_seconds,
        statement_timeout_ms=settings.database_statement_timeout_ms,
    )
    try:
        return await run_in_threadpool(
            repository.create_run, investigation_id, body.execution_mode, idempotency_key
        )
    except InvestigationNotFoundError:
        raise _error(404, "investigation_not_found", "Investigation not found.") from None
    except IdempotencyConflictError:
        raise _error(409, "idempotency_conflict", "The idempotency key was already used for a different request.") from None
    except ActiveRunExistsError:
        raise _error(409, "active_run_exists", "An active run already exists for this investigation.") from None
    except RunNotResumableError:
        raise _error(409, "run_not_resumable", "The latest run is not eligible for this operation.") from None
    except Api10ForbiddenError:
        raise _error(403, "forbidden", "The caller is not authorized to perform this operation.") from None
    except Api10UnavailableError:
        raise _error(503, SERVICE_UNAVAILABLE.code, SERVICE_UNAVAILABLE.message, True) from None
