"""Public API 11 health endpoint."""

from datetime import datetime, timezone

import psycopg

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from .database import check_database_connection
from .errors import ApiError, SERVICE_UNAVAILABLE, VALIDATION_ERROR

router = APIRouter()


@router.get("/api/v1/health", name="api11_health")
async def health(request: Request) -> dict[str, str]:
    # API 11 is a parameterless GET. The ASGI guard rejects bodies before
    # dispatch; this explicit check keeps the route contract self-contained.
    if request.query_params:
        raise ApiError(
            status_code=VALIDATION_ERROR.status_code,
            code=VALIDATION_ERROR.code,
            message=VALIDATION_ERROR.message,
            retryable=VALIDATION_ERROR.retryable,
        )

    settings = request.app.state.settings
    if not settings.database_url:
        request.app.state.log_safe_event(
            "readiness_failed",
            request_id=request.state.request_id,
            reason="required_configuration_unavailable",
        )
        raise ApiError(
            status_code=SERVICE_UNAVAILABLE.status_code,
            code=SERVICE_UNAVAILABLE.code,
            message=SERVICE_UNAVAILABLE.message,
            retryable=SERVICE_UNAVAILABLE.retryable,
        )

    try:
        database_ready = await run_in_threadpool(
            check_database_connection,
            settings.database_url,
            connect_timeout_seconds=settings.database_connect_timeout_seconds,
            statement_timeout_ms=settings.database_statement_timeout_ms,
        )
    except psycopg.Error:
        database_ready = False

    if not database_ready:
        request.app.state.log_safe_event(
            "readiness_failed",
            request_id=request.state.request_id,
            reason="database_unavailable",
        )
        raise ApiError(
            status_code=SERVICE_UNAVAILABLE.status_code,
            code=SERVICE_UNAVAILABLE.code,
            message=SERVICE_UNAVAILABLE.message,
            retryable=SERVICE_UNAVAILABLE.retryable,
        )

    timestamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return {
        "status": "healthy",
        "service": "oauth-investigation-api",
        "version": request.app.state.package_version,
        "timestamp": timestamp,
    }
