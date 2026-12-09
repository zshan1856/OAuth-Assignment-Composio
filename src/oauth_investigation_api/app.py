"""FastAPI application factory and process entry point."""

import json
import logging
import re
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .api1_body_limit import Api1BodyLimitMiddleware
from .api1_router import router as api1_router
from .api2_router import router as api2_router
from .api3_router import router as api3_router
from .api4_router import router as api4_router
from .api5_router import router as api5_router
from .api6_8_router import router as api6_8_router
from .api9_router import router as api9_router
from .api10_router import router as api10_router
from .api11_request_guard import Api11RequestGuardMiddleware
from .config import ApiSettings
from .capabilities import guide_capability, workspace_capability
from .errors import ApiError, INTERNAL_ERROR, VALIDATION_ERROR
from .health import router as health_router

SERVICE_NAME = "oauth-investigation-api"
DISTRIBUTION_NAME = "oauth-investigation-api"
ALLOWED_ORIGINS = (
    "https://oauth-agent-production.weweb.io",
    "https://oauth-agent-editor.weweb.io",
)
_VERSION_PATTERN = re.compile(
    r"^[0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc)[0-9]+)?"
    r"(?:\.post[0-9]+)?(?:\.dev[0-9]+)?"
    r"(?:\+[a-z0-9]+(?:[.-][a-z0-9]+)*)?$",
    re.IGNORECASE,
)
logger = logging.getLogger("oauth_investigation_api")


_BEARER_CREDENTIAL = re.compile(
    r"(?i)(authorization\s*[:=]\s*bearer\s+|bearer\s+)([A-Za-z0-9_-]{43})"
)


def _redact_bearer_text(value: str) -> str:
    """Remove canonical 256-bit bearer values from rendered log text."""
    return _BEARER_CREDENTIAL.sub(r"\1[REDACTED]", value)


def _install_process_log_redaction() -> None:
    """Sanitize records globally before any logger or handler can emit them.

    This covers Python LogRecords from the API, Uvicorn and libraries in this
    process. It cannot control Railway platform logs, external collectors, or
    telemetry agents that capture request headers outside Python logging.
    """
    current_factory = logging.getLogRecordFactory()
    if getattr(current_factory, "_oauth_bearer_redaction", False):
        return

    def redact_argument(value):
        if isinstance(value, str):
            return _redact_bearer_text(value)
        if isinstance(value, tuple):
            return tuple(redact_argument(item) for item in value)
        if isinstance(value, list):
            return [redact_argument(item) for item in value]
        if isinstance(value, dict):
            return {key: redact_argument(item) for key, item in value.items()}
        return value

    def redacting_factory(*args, **kwargs):
        record = current_factory(*args, **kwargs)

        # Preserve the message/argument structure required by specialised
        # formatters such as Uvicorn's AccessFormatter. Sanitize string
        # arguments in place structurally, without collapsing the tuple.
        record.msg = redact_argument(record.msg)
        record.args = redact_argument(record.args)
        original_get_message = record.getMessage

        # Also sanitize after %-formatting, covering credentials split between
        # the format string and its arguments.
        def sanitized_get_message():
            try:
                rendered = original_get_message()
            except Exception:
                return "[unrenderable log message]"
            return _redact_bearer_text(rendered)

        record.getMessage = sanitized_get_message
        return record

    redacting_factory._oauth_bearer_redaction = True
    logging.setLogRecordFactory(redacting_factory)


_install_process_log_redaction()


def installed_package_version() -> str:
    """Read and validate the installed distribution version; never invent a fallback."""
    try:
        package_version = version(DISTRIBUTION_NAME)
    except PackageNotFoundError as exc:
        raise RuntimeError("Required API package metadata is unavailable.") from exc
    if not _VERSION_PATTERN.fullmatch(package_version):
        raise RuntimeError("Required API package metadata is invalid.")
    return package_version


def _safe_json_log(event: str, **fields: str) -> None:
    payload = {"service": SERVICE_NAME, "event": event, **fields}
    logger.info(json.dumps(payload, separators=(",", ":"), sort_keys=True))


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.package_version = installed_package_version()
        app.state.settings = ApiSettings.from_environment()
        app.state.log_safe_event = _safe_json_log
        yield

    app = FastAPI(
        title="OAuth Investigation API",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(ALLOWED_ORIGINS),
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Idempotency-Key", "Authorization"],
    )
    app.add_middleware(Api1BodyLimitMiddleware)
    app.add_middleware(Api11RequestGuardMiddleware)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request.state.request_id = str(uuid4())

        # Authenticate API requests before FastAPI parses/validates route bodies.
        # This keeps missing or malformed capabilities consistently at HTTP 401,
        # including requests whose JSON body is independently invalid.
        path = request.url.path
        if request.method != "OPTIONS" and path.startswith("/api/v1/") and path != "/api/v1/health":
            guide_path = (
                path.endswith("/guide")
                or path.endswith("/guide-versions")
                or path.startswith("/api/v1/guide-versions/")
            )
            try:
                if guide_path:
                    guide_capability(request)
                else:
                    workspace_capability(request)
            except ApiError as exc:
                return JSONResponse(
                    status_code=exc.status_code,
                    content=exc.public_payload(request.state.request_id),
                )

        return await call_next(request)

    @app.exception_handler(ApiError)
    async def api_error_handler(request: Request, exc: ApiError):
        request_id = getattr(request.state, "request_id", str(uuid4()))
        return JSONResponse(status_code=exc.status_code, content=exc.public_payload(request_id))

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError):
        request_id = getattr(request.state, "request_id", str(uuid4()))
        error = ApiError(
            status_code=VALIDATION_ERROR.status_code,
            code=VALIDATION_ERROR.code,
            message=VALIDATION_ERROR.message,
            retryable=VALIDATION_ERROR.retryable,
        )
        return JSONResponse(status_code=error.status_code, content=error.public_payload(request_id))

    @app.exception_handler(Exception)
    async def unexpected_error_handler(request: Request, exc: Exception):
        request_id = getattr(request.state, "request_id", str(uuid4()))
        _safe_json_log("request_failed", request_id=request_id, code=INTERNAL_ERROR.code)
        return JSONResponse(status_code=INTERNAL_ERROR.status_code, content=INTERNAL_ERROR.public_payload(request_id))

    app.include_router(health_router)
    app.include_router(api1_router)
    app.include_router(api2_router)
    app.include_router(api3_router)
    app.include_router(api4_router)
    app.include_router(api5_router)
    app.include_router(api6_8_router)
    app.include_router(api9_router)
    app.include_router(api10_router)
    return app


app = create_app()


def main() -> None:
    import uvicorn
    uvicorn.run("oauth_investigation_api.app:app", host="0.0.0.0", port=8000, log_config=None)


if __name__ == "__main__":
    main()
