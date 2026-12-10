"""PostgreSQL repository for the API 1 atomic create operation."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import uuid4

import psycopg

from .api1_models import InvestigationCreateRequest
from .errors import ApiError, IDEMPOTENCY_CONFLICT
from .capabilities import derive_guide_share_token, set_capability_context, token_hash


API1_LOCK_TIMEOUT_MS = 2_000
API1_STATEMENT_TIMEOUT_MS = 5_000
API1_TRANSACTION_TIMEOUT_MS = 10_000


def canonical_request_hash(body: InvestigationCreateRequest, workspace_hash: bytes) -> str:
    """Hash the complete submitted request and workspace scope for idempotency."""
    canonical = {
        "application_name": body.application_name,
        "official_website_url": body.official_website_url,
        "scenario_description": body.scenario_description,
        "workspace_token_hash": workspace_hash.hex(),
    }
    encoded = json.dumps(
        canonical,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _decode_json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict):
        raise RuntimeError("Persisted API 1 response snapshot is invalid.")
    return value


class Api1Repository:
    """Create investigation, initial run, event, and replay snapshot atomically."""

    def __init__(
        self,
        database_url: str,
        *,
        connect: Callable[..., Any] = psycopg.connect,
        connect_timeout_seconds: int = 3,
    ) -> None:
        self._database_url = database_url
        self._connect = connect
        self._connect_timeout_seconds = connect_timeout_seconds

    def create_investigation(
        self,
        body: InvestigationCreateRequest,
        idempotency_key: str,
        workspace_token: str,
        *,
        package_version: str,
    ) -> dict[str, Any]:
        """Return the immutable creation snapshot or replay the stored snapshot."""
        workspace_hash = token_hash(workspace_token)
        request_hash = canonical_request_hash(body, workspace_hash)
        investigation_id = uuid4()
        run_id = uuid4()
        trace_id = uuid4()
        event_id = uuid4()
        created_at = datetime.now(timezone.utc)
        created_at_text = created_at.isoformat(timespec="microseconds").replace("+00:00", "Z")

        guide_share_token = derive_guide_share_token(workspace_token, investigation_id)
        guide_share_hash = token_hash(guide_share_token)

        response_snapshot = {
            "investigation_id": str(investigation_id),
            "application_id": None,
            "run_id": str(run_id),
            "trace_id": str(trace_id),
            "investigation_status": "queued",
            "run_number": 1,
            "created_at": created_at_text,
        }
        scenario_input: dict[str, Any] = {
            "submission_metadata": {
                "official_website_url_original": body.official_website_url,
            }
        }
        if body.scenario_description is not None:
            scenario_input["scenario_description"] = body.scenario_description

        # A single connection context owns the transaction. Any failure in the
        # investigation, run, or event write rolls all three back.
        with self._connect(
            self._database_url,
            connect_timeout=self._connect_timeout_seconds,
            options=(
                f"-c lock_timeout={API1_LOCK_TIMEOUT_MS} "
                f"-c statement_timeout={API1_STATEMENT_TIMEOUT_MS} "
                f"-c transaction_timeout={API1_TRANSACTION_TIMEOUT_MS}"
            ),
        ) as connection:
            # Verify the authenticated login for every write transaction. Health
            # readiness is not a substitute for checking the actual write session.
            set_capability_context(connection, workspace_hash, "workspace")
            database_role = connection.execute("SELECT session_user").fetchone()
            if database_role != ("oauth_api",):
                raise psycopg.OperationalError("API database connection must authenticate as oauth_api.")
            if connection.execute(
                "SELECT is_guide_token FROM private.oauth_api_reject_guide_token LIMIT 1"
            ).fetchone() is not None:
                raise ApiError(
                    status_code=401,
                    code="unauthorized",
                    message="A valid management capability is required.",
                    retryable=False,
                )

            inserted = connection.execute(
                """
                INSERT INTO private.oauth_investigations (
                    id, submitted_input, submitted_url, scenario_input,
                    create_idempotency_key, create_request_hash,
                    create_response_json, workspace_token_hash, guide_share_token_hash
                )
                VALUES (
                    %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s, %s
                )
                ON CONFLICT (create_idempotency_key)
                  WHERE create_idempotency_key IS NOT NULL
                DO NOTHING
                RETURNING id
                """,
                (
                    investigation_id,
                    body.application_name,
                    body.official_website_url_classification.normalized_url,
                    json.dumps(scenario_input, ensure_ascii=False, separators=(",", ":")),
                    idempotency_key,
                    request_hash,
                    json.dumps(response_snapshot, separators=(",", ":")),
                    workspace_hash,
                    guide_share_hash,
                ),
            ).fetchone()

            if inserted is None:
                existing = connection.execute(
                    """
                    SELECT create_request_hash, create_response_json
                    FROM private.oauth_investigations
                    WHERE create_idempotency_key = %s
                    """,
                    (idempotency_key,),
                ).fetchone()
                if existing is None:
                    # A conflicting key may belong to a different workspace and
                    # is intentionally hidden by RLS. Return the same conflict.
                    raise IDEMPOTENCY_CONFLICT
                existing_hash, existing_response = existing
                if existing_hash != request_hash:
                    raise IDEMPOTENCY_CONFLICT
                return _decode_json_object(existing_response)

            connection.execute(
                """
                INSERT INTO private.oauth_investigation_runs (
                    id, investigation_id, run_number, execution_mode,
                    status, available_at
                )
                VALUES (%s, %s, 1, 'initial', 'queued', %s)
                """,
                (run_id, investigation_id, created_at),
            )

            event = {
                "event_id": str(event_id),
                "event_version": "1.0",
                "event_type": "investigation.created",
                "event_timestamp": created_at_text,
                "run_id": str(run_id),
                "trace_id": str(trace_id),
                "stage_run_id": None,
                "parent_event_id": None,
                # The function requires transport sentinel 1, then allocates
                # the authoritative persisted per-run sequence itself.
                "sequence_number": 1,
                "producer": {
                    "producer_type": "deterministic_service",
                    "producer_name": "oauth-investigation-api",
                    "producer_version": package_version,
                },
                "payload": {},
                "artifact_refs": [],
                "error": None,
                "metadata": {"idempotency_key": f"api1-created:{investigation_id}"},
            }
            event_result = connection.execute(
                "SELECT event_id, sequence_number, replayed "
                "FROM private.oauth_append_event(%s::jsonb)",
                (json.dumps(event, separators=(",", ":")),),
            ).fetchone()
            if event_result is None or event_result[2] is True:
                raise RuntimeError("API 1 creation event was not appended as a new event.")

        return response_snapshot
