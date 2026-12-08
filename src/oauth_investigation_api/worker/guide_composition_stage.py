"""Stage 7 worker lifecycle: compose and persist a validated, unpublished guide draft."""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable
from uuid import UUID, uuid4

from .application_resolution import _append_event, _timestamp
from .guide_composition import (
    INPUT_CONTRACT,
    OUTPUT_CONTRACT,
    GuideCompositionError,
    compose_guide,
    persist_stage7_draft,
)
from .guide_composition_contract import GuideCompositionInput
from .guide_composition_repository import load_guide_composition_input
from .guide_composition_models import validate_guide_document
from .lease import WorkerLease, WorkerLeaseRepository
from .openai_structured_composer import OpenAIStructuredGenerationError

STAGE_NAME = "guide_composition"


@dataclass(frozen=True)
class GuideCompositionExecution:
    status: str
    detail: Any = None
    reason: str | None = None


class GuideCompositionStage:
    """Compose Stage 7 outside transactions and persist under the active lease.

    The composer is injected explicitly. No default live model client is created,
    and this stage never publishes to oauth_guide_versions.
    """

    def __init__(
        self,
        repository: WorkerLeaseRepository,
        *,
        composer: Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]],
    ) -> None:
        if not callable(composer):
            raise TypeError("A guide composer callable is required.")
        self.repository = repository
        self.composer = composer

    async def execute(self, lease: WorkerLease) -> GuideCompositionExecution:
        if not isinstance(lease, WorkerLease):
            raise TypeError("A valid in-memory worker lease is required.")

        attempt = await asyncio.to_thread(self._begin_stage, lease)
        if attempt.get("existing_output") is not None:
            return GuideCompositionExecution(
                status="completed",
                detail=attempt["existing_output"],
                reason="already_completed",
            )

        stage_run_id = attempt["stage_run_id"]
        trace_id = attempt["trace_id"]
        started_event_id = attempt["started_event_id"]
        attempt_number = attempt["attempt_number"]
        started_at = attempt["started_at"]

        try:
            snapshot = await asyncio.to_thread(
                load_guide_composition_input, self.repository, lease
            )
        except GuideCompositionError as exc:
            code = self._error_code(exc, "composition_snapshot_invalid")
            if code == "composition_snapshot_load_failed":
                await asyncio.to_thread(
                    self._persist_terminal,
                    lease,
                    stage_run_id,
                    trace_id,
                    started_event_id,
                    attempt_number,
                    started_at,
                    "failed",
                    code,
                    True,
                )
                return GuideCompositionExecution("failed", reason=code)
            await asyncio.to_thread(
                self._persist_terminal,
                lease,
                stage_run_id,
                trace_id,
                started_event_id,
                attempt_number,
                started_at,
                "blocked",
                code,
                False,
            )
            return GuideCompositionExecution("blocked", reason=code)

        expected_upstream = attempt.get("input_json", {}).get("upstream_stages", [])
        current_upstream = self._upstream_stage_refs(snapshot)
        if expected_upstream and expected_upstream != current_upstream:
            code = "upstream_snapshot_changed"
            await asyncio.to_thread(
                self._persist_terminal,
                lease,
                stage_run_id,
                trace_id,
                started_event_id,
                attempt_number,
                started_at,
                "blocked",
                code,
                False,
            )
            return GuideCompositionExecution("blocked", reason=code)

        try:
            await asyncio.to_thread(
                self._persist_input_reference, lease, stage_run_id, snapshot
            )
        except GuideCompositionError as exc:
            code = self._error_code(exc, "stage_input_persistence_failed")
            await asyncio.to_thread(
                self._persist_terminal,
                lease,
                stage_run_id,
                trace_id,
                started_event_id,
                attempt_number,
                started_at,
                "failed",
                code,
                False,
            )
            return GuideCompositionExecution("failed", reason=code)
        except Exception:
            code = "stage_input_persistence_failed"
            await asyncio.to_thread(
                self._persist_terminal,
                lease,
                stage_run_id,
                trace_id,
                started_event_id,
                attempt_number,
                started_at,
                "failed",
                code,
                True,
            )
            return GuideCompositionExecution("failed", reason=code)

        try:
            output = await compose_guide(snapshot, self.composer)
        except OpenAIStructuredGenerationError as exc:
            code = self._error_code(exc, "provider_unavailable")
            retryable = code in {
                "provider_timeout",
                "provider_rate_limited",
                "provider_unavailable",
                "provider_transport_error",
            }
            await asyncio.to_thread(
                self._persist_terminal,
                lease,
                stage_run_id,
                trace_id,
                started_event_id,
                attempt_number,
                started_at,
                "failed",
                code,
                retryable,
            )
            return GuideCompositionExecution("failed", reason=code)
        except GuideCompositionError as exc:
            code = self._error_code(exc, "guide_composition_failed")
            await asyncio.to_thread(
                self._persist_terminal,
                lease,
                stage_run_id,
                trace_id,
                started_event_id,
                attempt_number,
                started_at,
                "failed",
                code,
                False,
            )
            return GuideCompositionExecution("failed", reason=code)
        except Exception:
            code = "guide_composition_internal_error"
            await asyncio.to_thread(
                self._persist_terminal,
                lease,
                stage_run_id,
                trace_id,
                started_event_id,
                attempt_number,
                started_at,
                "failed",
                code,
                False,
            )
            return GuideCompositionExecution("failed", reason=code)

        try:
            await asyncio.to_thread(
                persist_stage7_draft,
                self.repository,
                lease,
                stage_run_id=stage_run_id,
                trace_id=trace_id,
                started_event_id=started_event_id,
                attempt_number=attempt_number,
                started_at=started_at,
                output=output,
            )
        except GuideCompositionError as exc:
            code = self._error_code(exc, "stage_persistence_validation_failed")
            await asyncio.to_thread(
                self._persist_terminal,
                lease,
                stage_run_id,
                trace_id,
                started_event_id,
                attempt_number,
                started_at,
                "failed",
                code,
                False,
            )
            return GuideCompositionExecution("failed", reason=code)
        except Exception:
            code = "stage_persistence_failed"
            await asyncio.to_thread(
                self._persist_terminal,
                lease,
                stage_run_id,
                trace_id,
                started_event_id,
                attempt_number,
                started_at,
                "failed",
                code,
                True,
            )
            return GuideCompositionExecution("failed", reason=code)
        return GuideCompositionExecution(
            status="completed",
            detail=output,
            reason="guide_draft_composed",
        )

    @staticmethod
    def _upstream_stage_refs(snapshot: GuideCompositionInput) -> list[dict[str, Any]]:
        return [
            {
                "stage_name": stage.stage_name,
                "stage_run_id": str(stage.stage_run_id),
                "attempt_number": stage.attempt_number,
                "status": stage.status,
            }
            for stage in snapshot.stages
        ]

    @staticmethod
    def _error_code(error: Exception, fallback: str) -> str:
        raw = getattr(error, "code", None)
        if not isinstance(raw, str) or not raw:
            raw = str(error)
        safe = re.sub(r"[^a-zA-Z0-9_.-]+", "_", raw).strip("_").lower()
        return safe[:96] or fallback

    def _begin_stage(self, lease: WorkerLease) -> dict[str, Any]:
        started_at = datetime.now(timezone.utc)
        with self.repository.fenced_transaction(lease) as connection:
            latest = connection.execute(
                """
                SELECT id,attempt_number,status,output_json,started_at,input_json
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name=%s
                ORDER BY attempt_number DESC,created_at DESC,id DESC
                LIMIT 1
                """,
                (lease.run_id, STAGE_NAME),
            ).fetchone()
            if latest is not None and latest[2] == "completed":
                existing = latest[3]
                if isinstance(existing, str):
                    existing = json.loads(existing)
                if (
                    isinstance(existing, dict)
                    and existing.get("contract_version") == OUTPUT_CONTRACT
                    and existing.get("composition_status") == "completed"
                    and isinstance(existing.get("provider"), str)
                    and bool(existing.get("provider"))
                    and isinstance(existing.get("model"), str)
                    and bool(existing.get("model"))
                    and isinstance(existing.get("generated_at"), str)
                    and isinstance(existing.get("guide_json"), dict)
                ):
                    try:
                        guide = validate_guide_document(existing["guide_json"])
                    except Exception:
                        raise GuideCompositionError("existing_stage_output_invalid") from None
                    metadata = guide.get("metadata")
                    if (
                        not isinstance(metadata, dict)
                        or metadata.get("investigation_run_id") != str(lease.run_id)
                        or metadata.get("provider") != existing.get("provider")
                        or metadata.get("model") != existing.get("model")
                        or metadata.get("generated_at") != existing.get("generated_at")
                    ):
                        raise GuideCompositionError("existing_stage_output_invalid")
                    return {"existing_output": {**existing, "guide_json": guide}}
                raise GuideCompositionError("existing_stage_output_invalid")

            if latest is not None and latest[2] is None:
                stage_run_id = UUID(str(latest[0]))
                attempt_number = int(latest[1])
                started_at = latest[4] or started_at
                active_input = latest[5]
                if isinstance(active_input, str):
                    active_input = json.loads(active_input)
                if not isinstance(active_input, dict) or active_input.get("contract_version") != INPUT_CONTRACT:
                    raise GuideCompositionError("active_stage_input_contract_mismatch")
                started_event = connection.execute(
                    """
                    SELECT event_id,trace_id
                    FROM private.oauth_investigation_events
                    WHERE run_id=%s AND stage_run_id=%s AND event_type='stage.started'
                    ORDER BY sequence_number
                    LIMIT 1
                    """,
                    (lease.run_id, stage_run_id),
                ).fetchone()
                if not isinstance(started_event, (tuple, list)) or len(started_event) != 2:
                    raise GuideCompositionError("active_stage_start_event_missing")
                return {
                    "stage_run_id": stage_run_id,
                    "trace_id": UUID(str(started_event[1])),
                    "started_event_id": UUID(str(started_event[0])),
                    "attempt_number": attempt_number,
                    "started_at": started_at,
                    "input_json": active_input,
                }

            attempt_number = int(latest[1]) + 1 if latest is not None else 1
            trace_row = connection.execute(
                """
                SELECT trace_id
                FROM private.oauth_investigation_events
                WHERE run_id=%s
                ORDER BY sequence_number DESC
                LIMIT 1
                """,
                (lease.run_id,),
            ).fetchone()
            if not isinstance(trace_row, (tuple, list)) or len(trace_row) != 1:
                raise GuideCompositionError("run_event_context_missing")
            trace_id = UUID(str(trace_row[0]))
            stage_run_id = uuid4()
            started_event_id = uuid4()
            connection.execute(
                """
                INSERT INTO private.oauth_investigation_stage_runs(
                    id,run_id,stage_name,attempt_number,input_json,started_at,updated_at
                ) VALUES (%s,%s,%s,%s,%s::jsonb,%s,clock_timestamp())
                """,
                (
                    stage_run_id,
                    lease.run_id,
                    STAGE_NAME,
                    attempt_number,
                    json.dumps({
                        "contract_version": INPUT_CONTRACT,
                        "upstream_selection": "latest_attempts",
                        "guide_schema_version": "1.0",
                    }, separators=(",", ":")),
                    started_at,
                ),
            )
            event = {
                "event_id": str(started_event_id),
                "event_version": "1.0",
                "event_type": "stage.started",
                "event_timestamp": _timestamp(started_at),
                "run_id": str(lease.run_id),
                "trace_id": str(trace_id),
                "stage_run_id": str(stage_run_id),
                "parent_event_id": None,
                "sequence_number": 1,
                "producer": {
                    "producer_type": "deterministic_service",
                    "producer_name": STAGE_NAME,
                    "producer_version": "1.0",
                },
                "payload": {
                    "stage_name": STAGE_NAME,
                    "attempt_number": attempt_number,
                    "execution_reason": lease.execution_mode,
                    "started_at": _timestamp(started_at),
                },
                "artifact_refs": [],
                "error": None,
                "metadata": {"idempotency_key": f"stage-started:{stage_run_id}"},
            }
            _, _, replayed = _append_event(connection, lease, event)
            if replayed:
                raise GuideCompositionError("stage_start_event_replayed")
        return {
            "stage_run_id": stage_run_id,
            "trace_id": trace_id,
            "started_event_id": started_event_id,
            "attempt_number": attempt_number,
            "started_at": started_at,
            "input_json": {
                "contract_version": INPUT_CONTRACT,
                "upstream_selection": "latest_attempts",
                "guide_schema_version": "1.0",
            },
        }

    def _persist_input_reference(
        self,
        lease: WorkerLease,
        stage_run_id: UUID,
        snapshot: GuideCompositionInput,
    ) -> None:
        input_json = {
            "contract_version": INPUT_CONTRACT,
            "upstream_stages": [
                {
                    "stage_name": stage.stage_name,
                    "stage_run_id": str(stage.stage_run_id),
                    "attempt_number": stage.attempt_number,
                    "status": stage.status,
                }
                for stage in snapshot.stages
            ],
            "source_count": len(snapshot.sources),
            "claim_count": len(snapshot.claims),
            "test_count": len(snapshot.tests),
            "guide_schema_version": "1.0",
        }
        with self.repository.fenced_transaction(lease) as connection:
            updated = connection.execute(
                """
                UPDATE private.oauth_investigation_stage_runs
                SET input_json=%s::jsonb,updated_at=clock_timestamp()
                WHERE id=%s AND run_id=%s AND stage_name=%s AND status IS NULL
                """,
                (
                    json.dumps(input_json, separators=(",", ":")),
                    stage_run_id,
                    lease.run_id,
                    STAGE_NAME,
                ),
            )
            if getattr(updated, "rowcount", 1) != 1:
                raise GuideCompositionError("stage_input_not_writable")

    def _persist_terminal(
        self,
        lease: WorkerLease,
        stage_run_id: UUID,
        trace_id: UUID,
        started_event_id: UUID,
        attempt_number: int,
        started_at: datetime,
        status: str,
        code: str,
        retryable: bool,
    ) -> None:
        if status not in {"blocked", "failed"}:
            raise ValueError("Invalid Stage 7 terminal status.")
        completed_at = datetime.now(timezone.utc)
        output = {
            "contract_version": OUTPUT_CONTRACT,
            "composition_status": status,
            "error_code": code,
        }
        error = None
        if status == "failed":
            if "rate_limit" in code:
                category = "rate_limit_error"
            elif "database" in code or "snapshot_load" in code or "persistence" in code:
                category = "database_error"
            elif "provider" in code or "timeout" in code:
                category = "provider_unavailable"
            elif any(token in code for token in (
                "validation", "schema", "output", "too_large", "serialization", "identity"
            )):
                category = "schema_validation_error"
            else:
                category = "internal_error"
            error = {
                "error_id": str(uuid4()),
                "error_code": code,
                "error_category": category,
                "message": "Guide composition could not be completed.",
                "retryable": bool(retryable),
                "retry_after_seconds": None,
                "http_status": None,
                "failed_component": STAGE_NAME,
                "details": {},
            }
        event_type = "stage.blocked" if status == "blocked" else "stage.failed"
        payload = {
            "stage_name": STAGE_NAME,
            "attempt_number": attempt_number,
            "stage_status": status,
        }
        if status == "blocked":
            payload.update({
                "blocking_reason": code,
                "description": "The persisted Stage 1–6 inputs did not satisfy the Stage 7 composition contract.",
            })
        else:
            payload.update({
                "failure_reason": code,
                "failed_at": _timestamp(completed_at),
                "retry_eligible": bool(retryable),
            })
        event = {
            "event_id": str(uuid4()),
            "event_version": "1.0",
            "event_type": event_type,
            "event_timestamp": _timestamp(completed_at),
            "run_id": str(lease.run_id),
            "trace_id": str(trace_id),
            "stage_run_id": str(stage_run_id),
            "parent_event_id": str(started_event_id),
            "sequence_number": 1,
            "producer": {
                "producer_type": "deterministic_service",
                "producer_name": STAGE_NAME,
                "producer_version": "1.0",
            },
            "payload": payload,
            "artifact_refs": [],
            "error": error,
            "metadata": {"idempotency_key": f"stage-{status}:{stage_run_id}"},
        }
        with self.repository.fenced_transaction(lease) as connection:
            row = connection.execute(
                """
                SELECT id,status FROM private.oauth_investigation_stage_runs
                WHERE id=%s AND run_id=%s AND stage_name=%s FOR UPDATE
                """,
                (stage_run_id, lease.run_id, STAGE_NAME),
            ).fetchone()
            if row is None or row[1] is not None:
                raise GuideCompositionError("stage_row_not_writable")
            _append_event(connection, lease, event)
            updated = connection.execute(
                """
                UPDATE private.oauth_investigation_stage_runs
                SET status=%s,output_json=%s::jsonb,error=%s::jsonb,
                    started_at=COALESCE(started_at,%s),completed_at=%s,
                    updated_at=clock_timestamp()
                WHERE id=%s AND run_id=%s AND stage_name=%s AND status IS NULL
                """,
                (
                    status,
                    json.dumps(output, separators=(",", ":")),
                    json.dumps(error, separators=(",", ":")) if error is not None else None,
                    started_at,
                    completed_at,
                    stage_run_id,
                    lease.run_id,
                    STAGE_NAME,
                ),
            )
            if getattr(updated, "rowcount", 1) != 1:
                raise GuideCompositionError("stage_row_not_writable")
