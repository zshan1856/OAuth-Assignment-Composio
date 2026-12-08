"""HTTP route for creating OAuth investigations (API 1)."""

from __future__ import annotations

from fastapi import APIRouter, Header, Request
import psycopg
from starlette.concurrency import run_in_threadpool

from .api1_dns_preflight import Api1DnsPreflightError, preflight_public_hostname
from .api1_models import InvestigationCreateRequest
from .api1_repository import Api1Repository
from .capabilities import workspace_bearer
from .errors import ApiError, SERVICE_UNAVAILABLE, VALIDATION_ERROR

router = APIRouter()


@router.post("/api/v1/investigations", status_code=201)
async def create_investigation(
    body: InvestigationCreateRequest,
    request: Request,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    authorization: str | None = Header(None, alias="Authorization"),
):
    """Validate, preflight explicit HTTPS URLs, then atomically enqueue a run."""
    if not idempotency_key.strip():
        raise ApiError(
            status_code=VALIDATION_ERROR.status_code,
            code=VALIDATION_ERROR.code,
            message=VALIDATION_ERROR.message,
            retryable=False,
        )

    bearer = workspace_bearer(request)
    classification = body.application_input_classification
    if classification.kind == "url":
        # Only explicitly supplied HTTPS URLs reach DNS. Names such as
        # "example.com" remain names and are resolved by the worker stage.
        from urllib.parse import urlsplit

        hostname = urlsplit(classification.normalized_url).hostname
        try:
            await preflight_public_hostname(hostname)
        except Api1DnsPreflightError:
            # Never disclose resolver reasons, answers, or network details.
            raise ApiError(
                status_code=VALIDATION_ERROR.status_code,
                code=VALIDATION_ERROR.code,
                message=VALIDATION_ERROR.message,
                retryable=False,
            ) from None

    settings = request.app.state.settings
    if not settings.database_url:
        raise ApiError(
            status_code=SERVICE_UNAVAILABLE.status_code,
            code=SERVICE_UNAVAILABLE.code,
            message=SERVICE_UNAVAILABLE.message,
            retryable=True,
        )

    repository = Api1Repository(settings.database_url)
    try:
        return await run_in_threadpool(
            repository.create_investigation,
            body,
            idempotency_key,
            bearer,
            package_version=request.app.state.package_version,
        )
    except psycopg.OperationalError:
        # Known connection/dependency failures are safe 503s. Other database
        # errors remain sanitized internal_error responses via the app handler.
        raise ApiError(
            status_code=SERVICE_UNAVAILABLE.status_code,
            code=SERVICE_UNAVAILABLE.code,
            message=SERVICE_UNAVAILABLE.message,
            retryable=True,
        ) from None
