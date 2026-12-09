"""Atomic PostgreSQL repository for API 9 — review response."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from .api9_models import ReviewResponseRequest
from .capabilities import set_capability_context


class ReviewNotFoundError(Exception):
    """The requested review does not exist in the investigation."""


class ReviewForbiddenError(Exception):
    """The database connection is not authenticated as oauth_api."""


class ReviewValidationError(Exception):
    """The request or stored review input definition is invalid."""


class ReviewIdempotencyConflictError(Exception):
    """The idempotency key was previously used for another request."""


class ReviewAlreadyResolvedError(Exception):
    """A different request already resolved the review."""


def canonical_review_request_hash(
    investigation_id: UUID,
    review_id: UUID,
    body: ReviewResponseRequest,
) -> str:
    """Hash the validated public request, excluding the idempotency header."""
    normalized_response = (
        None if body.action == "dismiss" else body.response.model_dump(mode="python")
    )
    canonical = {
        "investigation_id": str(investigation_id).lower(),
        "review_id": str(review_id).lower(),
        "action": body.action,
        "response": normalized_response,
    }
    encoded = json.dumps(
        canonical, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _decode_json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict):
        raise RuntimeError("Persisted API 9 response snapshot is invalid.")
    expected = {
        "investigation_id", "review_id", "review_state", "recorded_at",
        "event_id", "sequence_number", "investigation_status", "latest_run",
    }
    if set(value) != expected or not isinstance(value.get("latest_run"), dict):
        raise RuntimeError("Persisted API 9 response snapshot is invalid.")
    if set(value["latest_run"]) != {
        "run_id", "run_number", "status", "last_sequence_number",
        "started_at", "completed_at",
    }:
        raise RuntimeError("Persisted API 9 response snapshot is invalid.")
    return value


def _normalize_completion(
    definitions: Any,
    submitted_inputs: dict[str, str],
) -> dict[str, Any]:
    """Validate user answers against stored single_select definitions."""
    if not isinstance(definitions, list) or not definitions:
        raise ReviewValidationError

    normalized_definitions: list[tuple[str, bool, set[str]]] = []
    seen_keys: set[str] = set()
    for definition in definitions:
        if not isinstance(definition, dict):
            raise ReviewValidationError
        input_key = definition.get("input_key")
        input_type = definition.get("input_type")
        required = definition.get("required", False)
        options = definition.get("options")
        if (
            not isinstance(input_key, str)
            or not input_key
            or input_key in seen_keys
            or input_type != "single_select"
            or type(required) is not bool
            or not isinstance(options, list)
        ):
            raise ReviewValidationError

        seen_keys.add(input_key)
        option_values: set[str] = set()
        for option in options:
            if not isinstance(option, dict):
                raise ReviewValidationError
            option_value = option.get("value")
            option_label = option.get("label")
            if not isinstance(option_value, str) or not isinstance(option_label, str):
                raise ReviewValidationError
            option_values.add(option_value)
        normalized_definitions.append((input_key, required, option_values))

    if any(key not in seen_keys for key in submitted_inputs):
        raise ReviewValidationError
    for input_key, required, option_values in normalized_definitions:
        if required and input_key not in submitted_inputs:
            raise ReviewValidationError
        if input_key in submitted_inputs and submitted_inputs[input_key] not in option_values:
            raise ReviewValidationError

    resolution = "selected_option" if submitted_inputs else "provided_information"
    if len(normalized_definitions) == 1:
        input_key = normalized_definitions[0][0]
        decision: Any = submitted_inputs[input_key] if input_key in submitted_inputs else {}
    else:
        decision = dict(submitted_inputs)

    return {
        "resolution": resolution,
        "decision": decision,
        "submitted_inputs": dict(submitted_inputs),
        "resolution_summary": None,
    }


def _translate_database_error(exc: psycopg.Error) -> Exception | None:
    sqlstate = exc.sqlstate
    primary = getattr(getattr(exc, "diag", None), "message_primary", None)
    if sqlstate == "42501":
        return ReviewForbiddenError()
    if sqlstate == "22023":
        return ReviewValidationError()
    if sqlstate == "P0002":
        return ReviewNotFoundError()
    if sqlstate == "P0001":
        if primary == "idempotency key reused with different request":
            return ReviewIdempotencyConflictError()
        if primary in {
            "review already resolved by another request",
            "review cannot be resolved outside a running or needs_review run",
        }:
            return ReviewAlreadyResolvedError()
    return None


class Api9Repository:
    """Validate against stored review data and call the existing atomic DB function."""

    def __init__(
        self,
        database_url: str,
        *,
        connect: Callable[..., Any] = psycopg.connect,
        connect_timeout_seconds: int = 3,
        lock_timeout_ms: int = 2_000,
        statement_timeout_ms: int = 5_000,
        transaction_timeout_ms: int = 10_000,
        capability_hash: bytes | None = None,
    ) -> None:
        self._database_url = database_url
        self._connect = connect
        self._connect_timeout_seconds = connect_timeout_seconds
        self._lock_timeout_ms = lock_timeout_ms
        self._statement_timeout_ms = statement_timeout_ms
        self._transaction_timeout_ms = transaction_timeout_ms
        if capability_hash is not None and len(capability_hash) != 32:
            raise ValueError("Workspace capability hash must be 32 bytes.")
        self._capability_hash = capability_hash

    def respond_to_review(
        self,
        investigation_id: UUID,
        review_id: UUID,
        body: ReviewResponseRequest,
        idempotency_key: str,
    ) -> dict[str, Any]:
        request_hash = canonical_review_request_hash(investigation_id, review_id, body)
        options = (
            f"-c lock_timeout={int(self._lock_timeout_ms)} "
            f"-c statement_timeout={int(self._statement_timeout_ms)} "
            f"-c transaction_timeout={int(self._transaction_timeout_ms)}"
        )
        try:
            with self._connect(
                self._database_url,
                connect_timeout=self._connect_timeout_seconds,
                options=options,
            ) as connection:
                if self._capability_hash is not None:
                    set_capability_context(connection, self._capability_hash, "workspace")
                role = connection.execute("SELECT session_user").fetchone()
                if role != ("oauth_api",):
                    raise ReviewForbiddenError

                # The narrow view withholds worker lease metadata. Stage-level
                # reviews are read from the API-readable stage table.
                stored_review = connection.execute(
                    """
                    WITH review_candidates AS (
                        SELECT r.run_number, 0 AS source_priority, r.id AS run_id,
                               r.status AS run_status, entry.review
                        FROM private.oauth_investigation_run_review_state AS v
                        JOIN private.oauth_investigation_runs AS r ON r.id = v.run_id
                        CROSS JOIN LATERAL jsonb_array_elements(
                            COALESCE(v.review_state->'reviews', '[]'::jsonb)
                        ) AS entry(review)
                        WHERE v.investigation_id = %s
                          AND entry.review->>'review_id' = %s

                        UNION ALL

                        SELECT r.run_number, 1 AS source_priority, r.id AS run_id,
                               r.status AS run_status, entry.review
                        FROM private.oauth_investigation_stage_runs AS s
                        JOIN private.oauth_investigation_runs AS r ON r.id = s.run_id
                        CROSS JOIN LATERAL jsonb_array_elements(
                            COALESCE(s.review_state->'reviews', '[]'::jsonb)
                        ) AS entry(review)
                        WHERE r.investigation_id = %s
                          AND entry.review->>'review_id' = %s
                    )
                    SELECT run_id, run_status, review->>'status', review->'required_input'
                    FROM review_candidates
                    ORDER BY run_number DESC, source_priority DESC
                    LIMIT 1
                    """,
                    (investigation_id, str(review_id), investigation_id, str(review_id)),
                ).fetchone()
                if stored_review is None:
                    raise ReviewNotFoundError

                run_id, run_status, review_status, required_input = stored_review

                # Conflict detection precedes input validation, as required by the
                # stable idempotency contract.
                existing = connection.execute(
                    """
                    SELECT metadata->>'request_hash'
                    FROM private.oauth_investigation_events
                    WHERE run_id = %s AND idempotency_key = %s
                    """,
                    (run_id, idempotency_key),
                ).fetchone()
                if existing is not None and existing[0] != request_hash:
                    raise ReviewIdempotencyConflictError()
                if existing is None and (
                    review_status != "pending"
                    or run_status not in {"running", "needs_review"}
                ):
                    raise ReviewAlreadyResolvedError()

                normalized_response = None
                if body.action == "complete":
                    public_response = body.response.model_dump(mode="python")
                    if existing is not None:
                        # A matching hash proves this is the original request.
                        # The SQL function returns its persisted response before
                        # checking mutable review/run state.
                        submitted_inputs = public_response["submitted_inputs"]
                        normalized_response = {
                            "resolution": (
                                "selected_option" if submitted_inputs
                                else "provided_information"
                            ),
                            "decision": dict(submitted_inputs),
                            "submitted_inputs": dict(submitted_inputs),
                            "resolution_summary": public_response["resolution_summary"],
                        }
                    else:
                        definitions = (
                            required_input.get("inputs")
                            if isinstance(required_input, dict)
                            else None
                        )
                        normalized_response = _normalize_completion(
                            definitions, public_response["submitted_inputs"]
                        )
                        normalized_response["resolution_summary"] = (
                            public_response["resolution_summary"]
                        )

                db_response = None if normalized_response is None else Jsonb(normalized_response)
                result = connection.execute(
                    """
                    SELECT api_response, event_id, sequence_number, replayed
                    FROM private.oauth_respond_to_review(
                        %s, %s, %s, %s::jsonb, %s, %s
                    )
                    """,
                    (
                        investigation_id, review_id, body.action, db_response,
                        idempotency_key, request_hash,
                    ),
                ).fetchone()
                if result is None:
                    raise RuntimeError("API 9 database function returned no response.")
                return _decode_json_object(result[0])
        except psycopg.Error as exc:
            translated = _translate_database_error(exc)
            if translated is not None:
                raise translated from None
            raise
