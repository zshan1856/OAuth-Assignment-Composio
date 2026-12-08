"""Atomic PostgreSQL implementation of API 10 run acceptance.

This is bounded preflight only. Worker-side fingerprint, artifact-byte, freshness,
and full browser safety validation remain authoritative after claim.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import psycopg

from .capabilities import set_capability_context

class InvestigationNotFoundError(Exception): pass
class RunNotResumableError(Exception): pass
class ActiveRunExistsError(Exception): pass
class IdempotencyConflictError(Exception): pass
class Api10ForbiddenError(Exception): pass
class Api10UnavailableError(Exception): pass


def _canonical_hash(investigation_id: UUID, execution_mode: str) -> str:
    payload = {"investigation_id": str(investigation_id).lower(), "execution_mode": execution_mode}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _json(value: Any) -> Any:
    if isinstance(value, str):
        return json.loads(value)
    return value


def _snapshot(investigation_id, run_id, run_number, mode, created_at):
    timestamp = created_at
    if isinstance(timestamp, datetime):
        timestamp = timestamp.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    return {
        "investigation_id": str(investigation_id),
        "run_id": str(run_id),
        "run_number": int(run_number),
        "execution_mode": mode,
        "status": "queued",
        "created_at": str(timestamp),
    }


class Api10Repository:
    def __init__(self, database_url: str, *, connect: Callable[..., Any] = psycopg.connect,
                 connect_timeout_seconds: int = 3, lock_timeout_ms: int = 2_000,
                 statement_timeout_ms: int = 5_000, transaction_timeout_ms: int = 10_000,
                 capability_hash: bytes | None = None):
        self.database_url = database_url
        if capability_hash is not None and len(capability_hash) != 32:
            raise ValueError("Workspace capability hash must be 32 bytes.")
        self.capability_hash = capability_hash
        self.connect = connect
        self.connect_timeout_seconds = connect_timeout_seconds
        self.options = (
            f"-c lock_timeout={int(lock_timeout_ms)} "
            f"-c statement_timeout={int(statement_timeout_ms)} "
            f"-c transaction_timeout={int(transaction_timeout_ms)}"
        )

    def create_run(self, investigation_id: UUID, execution_mode: str, idempotency_key: str) -> dict[str, Any]:
        request_hash = _canonical_hash(investigation_id, execution_mode)
        try:
            with self.connect(self.database_url, connect_timeout=self.connect_timeout_seconds,
                              options=self.options) as conn:
                if self.capability_hash is not None:
                    set_capability_context(conn, self.capability_hash, "workspace")
                if conn.execute("SELECT session_user").fetchone() != ("oauth_api",):
                    raise Api10ForbiddenError()
                if not conn.execute(
                    "SELECT 1 FROM private.oauth_investigations WHERE id=%s", (investigation_id,)
                ).fetchone():
                    raise InvestigationNotFoundError()

                # Serialize run allocation and idempotency checks per investigation.
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                             (str(investigation_id),))

                prior = conn.execute(
                    """
                    SELECT request_hash, response_json
                    FROM private.oauth_investigation_runs
                    WHERE investigation_id=%s AND idempotency_key=%s
                    """, (investigation_id, idempotency_key)
                ).fetchone()
                if prior:
                    if prior[0] != request_hash:
                        raise IdempotencyConflictError()
                    return _json(prior[1])

                resume_prior = conn.execute(
                    """
                    SELECT entry->>'request_hash', entry->'response_json'
                    FROM private.oauth_investigation_runs r
                    CROSS JOIN LATERAL jsonb_array_elements(
                      CASE WHEN jsonb_typeof(r.resume_requests)='array'
                           THEN r.resume_requests ELSE '[]'::jsonb END
                    ) entry
                    WHERE r.investigation_id=%s AND entry->>'idempotency_key'=%s
                    """, (investigation_id, idempotency_key)
                ).fetchone()
                if resume_prior:
                    if resume_prior[0] != request_hash:
                        raise IdempotencyConflictError()
                    return _json(resume_prior[1])

                latest = conn.execute(
                    """
                    SELECT id, run_number, status, execution_mode, last_error,
                           created_at, resume_requests
                    FROM private.oauth_investigation_runs
                    WHERE investigation_id=%s
                    ORDER BY run_number DESC LIMIT 1
                    """, (investigation_id,)
                ).fetchone()
                if latest is None:
                    raise RunNotResumableError()
                run_id, run_number, status, old_mode, last_error, created_at, resume_requests = latest

                if conn.execute(
                    """
                    SELECT 1 FROM private.oauth_investigation_runs
                    WHERE investigation_id=%s AND status IN ('queued','running','needs_review')
                    LIMIT 1
                    """, (investigation_id,)
                ).fetchone():
                    raise ActiveRunExistsError()

                pending = conn.execute(
                    """
                    SELECT 1
                    FROM private.oauth_investigation_run_review_state rs
                    JOIN private.oauth_investigation_runs r ON r.id=rs.run_id
                    CROSS JOIN LATERAL jsonb_array_elements(
                      CASE WHEN jsonb_typeof(rs.review_state->'reviews')='array'
                           THEN rs.review_state->'reviews' ELSE '[]'::jsonb END
                    ) item
                    WHERE r.id=%s AND item->>'status'='pending'
                    UNION ALL
                    SELECT 1
                    FROM private.oauth_investigation_stage_runs s
                    CROSS JOIN LATERAL jsonb_array_elements(
                      CASE WHEN jsonb_typeof(s.review_state->'reviews')='array'
                           THEN s.review_state->'reviews' ELSE '[]'::jsonb END
                    ) item
                    WHERE s.run_id=%s AND item->>'status'='pending'
                    LIMIT 1
                    """, (run_id, run_id)
                ).fetchone()
                if pending:
                    raise RunNotResumableError()

                if execution_mode == "resume":
                    error = _json(last_error) if last_error is not None else {}
                    if status != "failed" or not isinstance(error, dict) or error.get("retryable") is not True:
                        raise RunNotResumableError()

                    # Structural preflight: legacy browser attempts without a complete
                    # resume marker are unsafe to repeat automatically. Other legacy
                    # stages are left for worker-side recomputation.
                    browser = conn.execute(
                        """
                        SELECT status, input_json, output_json
                        FROM private.oauth_investigation_stage_runs
                        WHERE run_id=%s AND stage_name='browser_execution'
                        ORDER BY attempt_number DESC LIMIT 1
                        """, (run_id,)
                    ).fetchone()
                    if browser:
                        bstatus, binput, boutput = browser
                        inp, out = _json(binput), _json(boutput)
                        if bstatus not in ("completed",) or not isinstance(inp, dict) or not isinstance(out, dict):
                            raise RunNotResumableError()
                        if not isinstance(inp.get("__resume"), dict) or not isinstance(out.get("__resume"), dict):
                            raise RunNotResumableError()

                    snapshot = _snapshot(investigation_id, run_id, run_number, "resume", created_at)
                    entry = {
                        "idempotency_key": idempotency_key,
                        "request_hash": request_hash,
                        "response_json": snapshot,
                        "accepted_at": datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z"),
                    }
                    updated = conn.execute(
                        """
                        UPDATE private.oauth_investigation_runs
                        SET execution_mode='resume', status='queued',
                            available_at=clock_timestamp(), completed_at=NULL,
                            updated_at=clock_timestamp(),
                            resume_requests=resume_requests || %s::jsonb
                        WHERE id=%s
                        RETURNING id
                        """, (json.dumps([entry], separators=(",", ":")), run_id)
                    ).fetchone()
                    if not updated:
                        # RLS can filter a row when lease/state eligibility changed
                        # between preflight and UPDATE. Never report 202 without a write.
                        raise RunNotResumableError()
                    return snapshot

                if execution_mode != "retry" or status != "partial":
                    raise RunNotResumableError()

                new_run_id = uuid4()
                # One timestamp is shared by the queued time and the immutable
                # response snapshot. created_at remains database-defaulted.
                result = conn.execute(
                    """
                    WITH accepted AS MATERIALIZED (SELECT transaction_timestamp() AS accepted_at)
                    INSERT INTO private.oauth_investigation_runs (
                      id, investigation_id, run_number, execution_mode, status,
                      available_at, idempotency_key, request_hash, response_json
                    )
                    SELECT %s, %s, %s, 'retry', 'queued', accepted_at, %s, %s,
                      jsonb_build_object(
                        'investigation_id', %s::text, 'run_id', %s::text,
                        'run_number', %s, 'execution_mode', 'retry',
                        'status', 'queued',
                        'created_at', to_char(accepted_at AT TIME ZONE 'UTC',
                          'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
                      )
                    FROM accepted
                    RETURNING response_json
                    """,
                    (new_run_id, investigation_id, run_number + 1, idempotency_key,
                     request_hash, investigation_id, new_run_id, run_number + 1)
                ).fetchone()
                if result is None:
                    raise RuntimeError("API 10 retry insert returned no response snapshot.")
                return _json(result[0])
        except (InvestigationNotFoundError, RunNotResumableError, ActiveRunExistsError,
                IdempotencyConflictError, Api10ForbiddenError):
            raise
        except psycopg.OperationalError:
            raise Api10UnavailableError() from None
        except psycopg.Error as exc:
            if exc.sqlstate == "42501":
                raise Api10ForbiddenError() from None
            if exc.sqlstate == "23505":
                raise ActiveRunExistsError() from None
            if exc.sqlstate in {"55P03", "57014", "53300", "57P03"}:
                raise Api10UnavailableError() from None
            if exc.sqlstate == "P0001":
                raise RunNotResumableError() from None
            raise
