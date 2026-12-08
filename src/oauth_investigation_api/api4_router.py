"""HTTP route for API 4 — latest run and stage progress."""

from uuid import UUID

import psycopg
from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from .api4_repository import Api4Repository, InvestigationNotFoundError
from .capabilities import workspace_capability
from .errors import ApiError, SERVICE_UNAVAILABLE

router = APIRouter()


@router.get("/api/v1/investigations/{investigation_id}/runs/latest")
async def get_latest_run(investigation_id: UUID, request: Request):
    """Return only the latest run and safe stage-progress projection."""
    settings = request.app.state.settings
    if not settings.database_url:
        raise ApiError(
            status_code=SERVICE_UNAVAILABLE.status_code,
            code=SERVICE_UNAVAILABLE.code,
            message=SERVICE_UNAVAILABLE.message,
            retryable=True,
        )

    repository = Api4Repository(
        capability_hash=workspace_capability(request),
        settings.database_url,
        connect_timeout_seconds=settings.database_connect_timeout_seconds,
        statement_timeout_ms=settings.database_statement_timeout_ms,
    )
    try:
        return await run_in_threadpool(repository.get_latest_run, investigation_id)
    except InvestigationNotFoundError:
        raise ApiError(
            status_code=404,
            code="investigation_not_found",
            message="Investigation not found.",
            retryable=False,
        ) from None
    except psycopg.OperationalError:
        raise ApiError(
            status_code=SERVICE_UNAVAILABLE.status_code,
            code=SERVICE_UNAVAILABLE.code,
            message=SERVICE_UNAVAILABLE.message,
            retryable=True,
        ) from None
