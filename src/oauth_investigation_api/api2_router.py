"""HTTP route for API 2 — list investigations."""

from __future__ import annotations

import psycopg
from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from .api2_cursor import CursorSigningKeyError, InvalidCursorError
from .api2_repository import Api2Repository
from .capabilities import workspace_capability
from .errors import ApiError, SERVICE_UNAVAILABLE, VALIDATION_ERROR

router = APIRouter()

_ALLOWED_STATUSES = frozenset(
    {"queued", "running", "needs_review", "completed", "partial", "failed", "cancelled"}
)
_ALLOWED_QUERY_PARAMETERS = frozenset({"status", "q", "limit", "cursor"})


def _validation_error() -> ApiError:
    return ApiError(
        status_code=VALIDATION_ERROR.status_code,
        code=VALIDATION_ERROR.code,
        message=VALIDATION_ERROR.message,
        retryable=False,
    )


def _service_unavailable() -> ApiError:
    return ApiError(
        status_code=SERVICE_UNAVAILABLE.status_code,
        code=SERVICE_UNAVAILABLE.code,
        message=SERVICE_UNAVAILABLE.message,
        retryable=True,
    )


@router.get("/api/v1/investigations")
async def list_investigations(
    request: Request,
    status: str | None = None,
    q: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
):
    """Return the approved investigation list projection."""
    supplied_names = [name for name, _ in request.query_params.multi_items()]
    if (
        any(name not in _ALLOWED_QUERY_PARAMETERS for name in supplied_names)
        or len(supplied_names) != len(set(supplied_names))
    ):
        raise _validation_error()
    if status is not None and status not in _ALLOWED_STATUSES:
        raise _validation_error()
    if limit is not None and not 1 <= limit <= 100:
        raise _validation_error()
    if cursor is not None and limit is None:
        raise _validation_error()

    capability_hash = workspace_capability(request)
    normalized_query = None if q is None or not q.strip() else q.strip()
    settings = request.app.state.settings
    if not settings.database_url:
        raise _service_unavailable()

    signing_key = settings.cursor_signing_key
    if limit is not None:
        if signing_key is None or len(signing_key.encode("utf-8")) < 32:
            raise _service_unavailable()
        signing_key_bytes = signing_key.encode("utf-8")
    else:
        signing_key_bytes = b""

    repository = Api2Repository(
        settings.database_url,
        cursor_signing_key=signing_key_bytes,
        connect_timeout_seconds=settings.database_connect_timeout_seconds,
        statement_timeout_ms=max(settings.database_statement_timeout_ms, 5_000),
        capability_hash=capability_hash,
    )
    try:
        return await run_in_threadpool(
            repository.list_investigations,
            status=status,
            query=normalized_query,
            limit=limit,
            cursor=cursor,
        )
    except InvalidCursorError:
        raise _validation_error() from None
    except CursorSigningKeyError:
        raise _service_unavailable() from None
    except psycopg.OperationalError:
        raise _service_unavailable() from None
