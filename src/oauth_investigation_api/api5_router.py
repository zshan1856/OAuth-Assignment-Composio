"""HTTP route for API 5 — run event history and public redaction."""

from uuid import UUID

import psycopg
from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from .api5_projection import EventProjectionError, PublicEventHistory
from .api5_repository import Api5Repository, RunNotFoundError
from .capabilities import workspace_capability
from .errors import ApiError, INTERNAL_ERROR, SERVICE_UNAVAILABLE, VALIDATION_ERROR

router = APIRouter()
_ALLOWED_QUERY_PARAMETERS = frozenset({"after_sequence", "limit"})


def _api_error(template: ApiError) -> ApiError:
    return ApiError(
        status_code=template.status_code,
        code=template.code,
        message=template.message,
        retryable=template.retryable,
    )


@router.get("/api/v1/runs/{run_id}/events", response_model=PublicEventHistory)
async def get_run_events(
    run_id: UUID,
    request: Request,
    after_sequence: int = 0,
    limit: int = 100,
):
    """Return a sequence-paginated, explicitly redacted public event history."""
    names = [name for name, _ in request.query_params.multi_items()]
    if (
        any(name not in _ALLOWED_QUERY_PARAMETERS for name in names)
        or len(names) != len(set(names))
    ):
        raise _api_error(VALIDATION_ERROR)
    if after_sequence < 0 or not 1 <= limit <= 500:
        raise _api_error(VALIDATION_ERROR)

    settings = request.app.state.settings
    if not settings.database_url:
        raise _api_error(SERVICE_UNAVAILABLE)

    repository = Api5Repository(
        capability_hash=workspace_capability(request),
        settings.database_url,
        connect_timeout_seconds=settings.database_connect_timeout_seconds,
        statement_timeout_ms=max(settings.database_statement_timeout_ms, 5_000),
    )
    try:
        return await run_in_threadpool(
            repository.get_run_events,
            run_id,
            after_sequence=after_sequence,
            limit=limit,
        )
    except RunNotFoundError:
        raise ApiError(
            status_code=404,
            code="run_not_found",
            message="Run not found.",
            retryable=False,
        ) from None
    except EventProjectionError:
        # Never serialize or log the malformed persisted event.
        raise _api_error(INTERNAL_ERROR) from None
    except psycopg.Error:
        raise _api_error(SERVICE_UNAVAILABLE) from None
