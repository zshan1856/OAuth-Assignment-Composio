"""HTTP routes for APIs 6–8 — published guide read operations."""

import psycopg
from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from uuid import UUID

from .api6_8_repository import (
    Api6To8Repository,
    GuideNotFoundError,
    GuideVersionNotFoundError,
    InvestigationNotFoundError,
)
from .capabilities import guide_capability
from .errors import ApiError, SERVICE_UNAVAILABLE, VALIDATION_ERROR

router = APIRouter()
_ALLOWED_HISTORY_QUERY_PARAMETERS = frozenset({"limit", "offset"})


def _error(status_code: int, code: str, message: str, retryable: bool = False) -> ApiError:
    return ApiError(
        status_code=status_code,
        code=code,
        message=message,
        retryable=retryable,
    )


def _repository(request: Request) -> Api6To8Repository:
    settings = request.app.state.settings
    if not settings.database_url:
        raise _error(
            SERVICE_UNAVAILABLE.status_code,
            SERVICE_UNAVAILABLE.code,
            SERVICE_UNAVAILABLE.message,
            SERVICE_UNAVAILABLE.retryable,
        )
    return Api6To8Repository(
        settings.database_url,
        capability_hash=guide_capability(request),
        connect_timeout_seconds=settings.database_connect_timeout_seconds,
        statement_timeout_ms=max(settings.database_statement_timeout_ms, 5_000),
    )


def _validate_no_query_parameters(request: Request) -> None:
    if request.query_params:
        raise _error(
            VALIDATION_ERROR.status_code,
            VALIDATION_ERROR.code,
            VALIDATION_ERROR.message,
        )


@router.get("/api/v1/investigations/{investigation_id}/guide")
async def get_latest_guide(investigation_id: UUID, request: Request):
    """Return latest published guide metadata, excluding the full guide JSON."""
    _validate_no_query_parameters(request)
    repository = _repository(request)
    try:
        return await run_in_threadpool(
            repository.get_latest_guide, investigation_id
        )
    except InvestigationNotFoundError:
        raise _error(404, "investigation_not_found", "Investigation not found.") from None
    except GuideNotFoundError:
        raise _error(404, "guide_not_found", "Published guide not found.") from None
    except psycopg.Error:
        raise _error(
            SERVICE_UNAVAILABLE.status_code,
            SERVICE_UNAVAILABLE.code,
            SERVICE_UNAVAILABLE.message,
            SERVICE_UNAVAILABLE.retryable,
        ) from None


@router.get("/api/v1/investigations/{investigation_id}/guide-versions")
async def list_guide_versions(
    investigation_id: UUID, request: Request, limit: int = 20, offset: int = 0
):
    """Return newest-first published guide metadata with offset pagination."""
    names = [name for name, _ in request.query_params.multi_items()]
    if (
        any(name not in _ALLOWED_HISTORY_QUERY_PARAMETERS for name in names)
        or len(names) != len(set(names))
        or not 1 <= limit <= 100
        or offset < 0
    ):
        raise _error(
            VALIDATION_ERROR.status_code,
            VALIDATION_ERROR.code,
            VALIDATION_ERROR.message,
        )

    repository = _repository(request)
    try:
        return await run_in_threadpool(
            repository.list_guide_versions,
            investigation_id,
            limit=limit,
            offset=offset,
        )
    except InvestigationNotFoundError:
        raise _error(404, "investigation_not_found", "Investigation not found.") from None
    except psycopg.Error:
        raise _error(
            SERVICE_UNAVAILABLE.status_code,
            SERVICE_UNAVAILABLE.code,
            SERVICE_UNAVAILABLE.message,
            SERVICE_UNAVAILABLE.retryable,
        ) from None


@router.get("/api/v1/guide-versions/{guide_version_id}")
async def get_guide_version(guide_version_id: UUID, request: Request):
    """Return one immutable published version, including its persisted JSONB guide."""
    _validate_no_query_parameters(request)
    repository = _repository(request)
    try:
        return await run_in_threadpool(
            repository.get_guide_version, guide_version_id
        )
    except GuideVersionNotFoundError:
        raise _error(404, "guide_version_not_found", "Published guide version not found.") from None
    except psycopg.Error:
        raise _error(
            SERVICE_UNAVAILABLE.status_code,
            SERVICE_UNAVAILABLE.code,
            SERVICE_UNAVAILABLE.message,
            SERVICE_UNAVAILABLE.retryable,
        ) from None
