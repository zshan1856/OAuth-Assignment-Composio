"""Stage 9 immutable publication of a Stage 8 validated OAuth guide."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from .application_resolution import _append_event, _timestamp
from .guide_validation_stage import (
    GuideValidationError,
    OUTPUT_CONTRACT as STAGE8_OUTPUT_CONTRACT,
    _canonical_hash,
    _json_object,
)
from .guide_composition import OUTPUT_CONTRACT as STAGE7_OUTPUT_CONTRACT
from .guide_composition_models import validate_guide_document
from .lease import WorkerLease, WorkerLeaseRepository

STAGE_NAME = "guide_publication"
INPUT_CONTRACT = "guide_publication.input.v1"
OUTPUT_CONTRACT = "guide_publication.output.v1"


class GuidePublicationError(RuntimeError):
    """Stable, non-sensitive Stage 9 publication failure."""


@dataclass(frozen=True)
class GuidePublicationExecution:
    status: str
    detail: Any = None
    reason: str | None = None


class GuidePublicationStage:
    """Publish only the exact guide draft accepted by Stage 8.

    The immutable version insert, Stage 9 output and terminal event share one
    lease-fenced transaction. A committed completed attempt is reused on retry.
    """

    def __init__(self, repository: WorkerLeaseRepository) -> None:
        self.repository = repository

    async def execute(self, lease: WorkerLease) -> GuidePublicationExecution:
        if not isinstance(lease, WorkerLease):
            raise TypeError("A valid in-memory worker lease is required.")
        attempt: dict[str, Any] | None = None
        try:
            source = await asyncio.to_thread(self._load_eligible_guide, lease)
            stage7 = source["stage7"]
            stage8 = source["stage8"]
            guide = source["guide"]
            guide_hash = source["guide_sha256"]
            stage_input = {
                "contract_version": INPUT_CONTRACT,
                "stage7_run_id": str(stage7["stage_run_id"]),
                "stage7_attempt_number": stage7["attempt_number"],
                "stage8_run_id": str(stage8["stage_run_id"]),
                "stage8_attempt_number": stage8["attempt_number"],
                "stage7_guide_sha256": guide_hash,
                "validation_status": "valid",
            }
            attempt = await asyncio.to_thread(self._begin_stage, lease, stage_input)
            if attempt.get("existing_output") is not None:
                return GuidePublicationExecution(
                    "completed", attempt["existing_output"], "already_published"
                )
            output = await asyncio.to_thread(
                self._publish_and_complete, lease, attempt, stage7, stage8, guide, guide_hash
            )
            return GuidePublicationExecution("completed", output, "guide_published")
        except GuideValidationError as exc:
            return GuidePublicationExecution("blocked", reason=str(exc))
        except GuidePublicationError as exc:
            if attempt is not None and attempt.get("existing_output") is None:
                try:
                    await asyncio.to_thread(self._persist_blocked, lease, attempt, str(exc))
                except Exception:
                    pass
            return GuidePublicationExecution("blocked", reason=str(exc))
        except Exception as exc:
            # Persist only a sanitized exception class, never raw database/provider text.
            exception_type = type(exc).__name__.casefold()
            safe_suffix = "".join(ch for ch in exception_type if ch.isalnum() or ch == "_")[:48]
            failure_code = "guide_publication_internal_error_" + (safe_suffix or "unknown")
            if attempt is not None and attempt.get("existing_output") is None:
                try:
                    await asyncio.to_thread(
                        self._persist_failure, lease, attempt, failure_code
                    )
                except Exception:
                    pass
            return GuidePublicationExecution("failed", reason=failure_code)

    def _load_eligible_guide(self, lease: WorkerLease) -> dict[str, Any]:
        """Read and reconcile Stage 7/8 terminal records under the current lease."""
        with self.repository.fenced_transaction(lease) as connection:
            stage_rows = connection.execute(
                """
                SELECT DISTINCT ON (stage_name)
                       id,stage_name,attempt_number,status,input_json,output_json
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name IN ('guide_composition','guide_validation')
                ORDER BY stage_name,attempt_number DESC,created_at DESC,id DESC
                """,
                (lease.run_id,),
            ).fetchall()
        by_name = {row[1]: row for row in stage_rows}
        if set(by_name) != {"guide_composition", "guide_validation"}:
            raise GuideValidationError("publication_upstream_stage_missing")
        row7 = by_name["guide_composition"]
        row8 = by_name["guide_validation"]
        if row7[3] != "completed":
            raise GuideValidationError("publication_stage7_not_completed")
        if row8[3] != "completed":
            raise GuideValidationError("publication_stage8_not_completed")
        input7 = _json_object(row7[4])
        output7 = _json_object(row7[5])
        input8 = _json_object(row8[4])
        output8 = _json_object(row8[5])
        if (
            output7.get("contract_version") != STAGE7_OUTPUT_CONTRACT
            or output7.get("composition_status") != "completed"
            or output8.get("contract_version") != STAGE8_OUTPUT_CONTRACT
            or output8.get("validation_status") != "valid"
        ):
            raise GuideValidationError("publication_validation_not_valid")
        guide = output7.get("guide_json")
        if not isinstance(guide, dict):
            raise GuideValidationError("publication_guide_missing")
        try:
            guide = validate_guide_document(guide)
        except Exception:
            raise GuideValidationError("publication_guide_schema_invalid") from None
        guide_hash = _canonical_hash(guide)
        if (
            input8.get("stage7_guide_sha256") != guide_hash
            or output8.get("guide_sha256") != guide_hash
            or str(output8.get("validated_stage7_run_id")) != str(row7[0])
            or str(input8.get("stage7_run_id")) != str(row7[0])
            or input8.get("stage7_attempt_number") != int(row7[2])
            or input8.get("upstream_snapshot_sha256") != input7.get("input_snapshot_sha256")
            or input7.get("input_snapshot_sha256") is None
        ):
            raise GuideValidationError("publication_stage7_stage8_hash_mismatch")
        metadata = guide.get("metadata")
        if (
            not isinstance(metadata, dict)
            or metadata.get("investigation_run_id") != str(lease.run_id)
        ):
            raise GuideValidationError("publication_guide_run_identity_mismatch")
        return {
            "stage7": {"stage_run_id": UUID(str(row7[0])), "attempt_number": int(row7[2])},
            "stage8": {"stage_run_id": UUID(str(row8[0])), "attempt_number": int(row8[2])},
            "guide": guide,
            "guide_sha256": guide_hash,
        }

    def _begin_stage(self, lease: WorkerLease, stage_input: dict[str, Any]) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        with self.repository.fenced_transaction(lease) as connection:
            latest = connection.execute(
                """
                SELECT id,attempt_number,status,input_json,output_json,started_at
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name=%s
                ORDER BY attempt_number DESC,created_at DESC,id DESC LIMIT 1
                """,
                (lease.run_id, STAGE_NAME),
            ).fetchone()
            input_hash = _canonical_hash(stage_input)
            if latest is not None and latest[2] == "completed":
                old_input = _json_object(latest[3])
                old_output = _json_object(latest[4])
                if (
                    old_input.get("input_sha256") == input_hash
                    and old_output.get("contract_version") == OUTPUT_CONTRACT
                    and old_output.get("publication_status") == "published"
                ):
                    return {"existing_output": old_output}
            if latest is not None and latest[2] is None and latest[5] is not None:
                stage_id = UUID(str(latest[0]))
                started = connection.execute(
                    """
                    SELECT event_id,trace_id FROM private.oauth_investigation_events
                    WHERE run_id=%s AND stage_run_id=%s AND event_type='stage.started'
                    ORDER BY sequence_number LIMIT 1
                    """,
                    (lease.run_id, stage_id),
                ).fetchone()
                active_input = _json_object(latest[3])
                if (
                    not isinstance(started, (tuple, list)) or len(started) != 2
                    or active_input.get("input_sha256") != input_hash
                ):
                    raise GuidePublicationError("active_publication_attempt_mismatch")
                return {
                    "stage_run_id": stage_id, "attempt_number": int(latest[1]),
                    "trace_id": UUID(str(started[1])), "started_event_id": UUID(str(started[0])),
                    "started_at": latest[5], "input_json": active_input,
                }
            attempt_number = int(latest[1]) + 1 if latest is not None else 1
            trace = connection.execute(
                """
                SELECT trace_id FROM private.oauth_investigation_events
                WHERE run_id=%s ORDER BY sequence_number DESC LIMIT 1
                """,
                (lease.run_id,),
            ).fetchone()
            if not isinstance(trace, (tuple, list)) or len(trace) != 1:
                raise GuidePublicationError("publication_event_context_missing")
            stored_input = {**stage_input, "input_sha256": input_hash}
            inserted = connection.execute(
                """
                INSERT INTO private.oauth_investigation_stage_runs(
                    run_id,stage_name,attempt_number,input_json,updated_at
                ) VALUES (%s,%s,%s,%s::jsonb,clock_timestamp()) RETURNING id
                """,
                (lease.run_id, STAGE_NAME, attempt_number,
                 json.dumps(stored_input, ensure_ascii=False, separators=(",", ":"))),
            ).fetchone()
            if not isinstance(inserted, (tuple, list)) or len(inserted) != 1:
                raise GuidePublicationError("publication_stage_creation_failed")
            stage_id = UUID(str(inserted[0]))
            trace_id = UUID(str(trace[0]))
            started_id = uuid4()
            event = {
                "event_id": str(started_id), "event_version": "1.0",
                "event_type": "stage.started", "event_timestamp": _timestamp(now),
                "run_id": str(lease.run_id), "trace_id": str(trace_id),
                "stage_run_id": str(stage_id), "parent_event_id": None,
                "sequence_number": 1,
                "producer": {"producer_type": "deterministic_service",
                             "producer_name": STAGE_NAME, "producer_version": "1.0"},
                "payload": {"stage_name": STAGE_NAME, "attempt_number": attempt_number,
                            "execution_reason": lease.execution_mode, "started_at": _timestamp(now)},
                "artifact_refs": [], "error": None,
                "metadata": {"idempotency_key": "stage-started:" + str(stage_id)},
            }
            _, _, replayed = _append_event(connection, lease, event)
            if replayed:
                raise GuidePublicationError("publication_start_event_replayed")
            return {
                "stage_run_id": stage_id, "attempt_number": attempt_number,
                "trace_id": trace_id, "started_event_id": started_id,
                "started_at": now, "input_json": stored_input,
            }

    def _publish_and_complete(
        self, lease: WorkerLease, attempt: dict[str, Any],
        stage7: dict[str, Any], stage8: dict[str, Any],
        guide: dict[str, Any], guide_hash: str,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        stage_id = attempt["stage_run_id"]
        with self.repository.fenced_transaction(lease) as connection:
            stage_row = connection.execute(
                """
                SELECT status FROM private.oauth_investigation_stage_runs
                WHERE id=%s AND run_id=%s AND stage_name=%s FOR UPDATE
                """,
                (stage_id, lease.run_id, STAGE_NAME),
            ).fetchone()
            if stage_row is None or stage_row[0] is not None:
                raise GuidePublicationError("publication_stage_not_writable")
            # Recheck the exact upstream rows in the publication transaction to close
            # the gap between eligibility inspection and the immutable insert.
            current = connection.execute(
                """
                SELECT s7.id,s7.status,s7.output_json,s8.id,s8.status,s8.input_json,s8.output_json,s7.input_json,s7.attempt_number
                FROM private.oauth_investigation_stage_runs s7
                JOIN private.oauth_investigation_stage_runs s8 ON s8.run_id=s7.run_id
                WHERE s7.id=%s AND s8.id=%s AND s7.run_id=%s
                  AND s7.stage_name='guide_composition' AND s8.stage_name='guide_validation'
                FOR SHARE OF s7,s8
                """,
                (stage7["stage_run_id"], stage8["stage_run_id"], lease.run_id),
            ).fetchone()
            if current is None or current[1] != "completed" or current[4] != "completed":
                raise GuidePublicationError("publication_upstream_changed")
            live_stage7 = _json_object(current[2])
            live_guide = live_stage7.get("guide_json")
            live_stage7_input = _json_object(current[7])
            live_stage8_input = _json_object(current[5])
            live_validation = _json_object(current[6])
            if (
                live_stage7.get("contract_version") != STAGE7_OUTPUT_CONTRACT
                or live_stage7.get("composition_status") != "completed"
                or not isinstance(live_guide, dict)
                or _canonical_hash(live_guide) != guide_hash
                or live_validation.get("contract_version") != STAGE8_OUTPUT_CONTRACT
                or live_validation.get("validation_status") != "valid"
                or live_validation.get("guide_sha256") != guide_hash
                or live_stage8_input.get("stage7_guide_sha256") != guide_hash
                or str(live_validation.get("validated_stage7_run_id")) != str(stage7["stage_run_id"])
                or str(live_stage8_input.get("stage7_run_id")) != str(stage7["stage_run_id"])
                or live_stage8_input.get("stage7_attempt_number") != int(current[8])
                or not live_stage7_input.get("input_snapshot_sha256")
                or live_stage8_input.get("upstream_snapshot_sha256") != live_stage7_input.get("input_snapshot_sha256")
            ):
                raise GuidePublicationError("publication_validation_snapshot_changed")
            guide_json_text = json.dumps(
                guide, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            )
            draft_hash_row = connection.execute(
                """
                SELECT encode(extensions.digest(convert_to(%s::jsonb::text,'UTF8'),'sha256'),'hex')
                """,
                (guide_json_text,),
            ).fetchone()
            if not isinstance(draft_hash_row, (tuple, list)) or len(draft_hash_row) != 1:
                raise GuidePublicationError("publication_hash_calculation_failed")
            published = connection.execute(
                """
                SELECT guide_version_id,version_number,schema_version,readiness_score,
                       published_at,content_hash
                FROM private.oauth_publish_guide(%s,%s,%s::jsonb,%s,%s,%s,%s)
                """,
                (lease.investigation_id, lease.run_id, guide_json_text, draft_hash_row[0],
                 self.repository.worker_id, lease.lease_generation, lease.lease_capability),
            ).fetchone()
            if not isinstance(published, (tuple, list)) or len(published) != 6:
                raise GuidePublicationError("publication_function_response_invalid")
            guide_id, version, schema_version, readiness_score, published_at, content_hash = published
            stored = connection.execute(
                """
                SELECT guide_json FROM private.oauth_guide_versions
                WHERE id=%s AND investigation_id=%s AND source_run_id=%s
                """,
                (guide_id, lease.investigation_id, lease.run_id),
            ).fetchone()
            if not isinstance(stored, (tuple, list)) or len(stored) != 1:
                raise GuidePublicationError("published_guide_readback_failed")
            final_guide = _json_object(stored[0])
            try:
                final_guide = validate_guide_document(final_guide)
            except Exception:
                raise GuidePublicationError("published_guide_schema_invalid") from None
            output = {
                "contract_version": OUTPUT_CONTRACT,
                "publication_status": "published",
                "guide_version_id": str(guide_id),
                "version_number": int(version),
                "schema_version": schema_version,
                "readiness_score": readiness_score,
                "published_at": _timestamp(published_at),
                "content_hash": content_hash,
                "guide_json": final_guide,
                "validated_stage7_run_id": str(stage7["stage_run_id"]),
                "validated_stage8_run_id": str(stage8["stage_run_id"]),
                "validated_guide_sha256": guide_hash,
            }
            event = {
                "event_id": str(uuid4()), "event_version": "1.0",
                "event_type": "stage.completed", "event_timestamp": _timestamp(now),
                "run_id": str(lease.run_id), "trace_id": str(attempt["trace_id"]),
                "stage_run_id": str(stage_id), "parent_event_id": str(attempt["started_event_id"]),
                "sequence_number": 1,
                "producer": {"producer_type": "deterministic_service",
                             "producer_name": STAGE_NAME, "producer_version": "1.0"},
                "payload": {
                    "stage_name": STAGE_NAME, "attempt_number": attempt["attempt_number"],
                    "stage_status": "completed",
                    "started_at": _timestamp(attempt["started_at"]),
                    "completed_at": _timestamp(now),
                    "duration_ms": max(0, int((now - attempt["started_at"]).total_seconds() * 1000)),
                },
                "artifact_refs": [{
                    "artifact_id": str(guide_id), "artifact_type": "oauth_guide_version",
                    "schema_version": schema_version, "relationship": "output",
                }],
                "error": None,
                "metadata": {"idempotency_key": "stage-completed:" + str(stage_id)},
            }
            _append_event(connection, lease, event)
            updated = connection.execute(
                """
                UPDATE private.oauth_investigation_stage_runs
                SET output_json=%s::jsonb,updated_at=clock_timestamp()
                WHERE id=%s AND run_id=%s AND stage_name=%s
                """,
                (json.dumps(output, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                 stage_id, lease.run_id, STAGE_NAME),
            )
            if getattr(updated, "rowcount", 1) != 1:
                raise GuidePublicationError("publication_stage_not_writable")
            return output


    def _persist_blocked(
        self, lease: WorkerLease, attempt: dict[str, Any], reason: str
    ) -> None:
        now = datetime.now(timezone.utc)
        with self.repository.fenced_transaction(lease) as connection:
            row = connection.execute(
                """
                SELECT status FROM private.oauth_investigation_stage_runs
                WHERE id=%s AND run_id=%s AND stage_name=%s FOR UPDATE
                """,
                (attempt["stage_run_id"], lease.run_id, STAGE_NAME),
            ).fetchone()
            if row is None or row[0] is not None:
                raise GuidePublicationError("publication_stage_not_writable")
            output = {
                "contract_version": OUTPUT_CONTRACT,
                "publication_status": "blocked",
                "error_code": reason,
            }
            event = {
                "event_id": str(uuid4()), "event_version": "1.0",
                "event_type": "stage.blocked", "event_timestamp": _timestamp(now),
                "run_id": str(lease.run_id), "trace_id": str(attempt["trace_id"]),
                "stage_run_id": str(attempt["stage_run_id"]),
                "parent_event_id": str(attempt["started_event_id"]), "sequence_number": 1,
                "producer": {"producer_type": "deterministic_service",
                             "producer_name": STAGE_NAME, "producer_version": "1.0"},
                "payload": {
                    "stage_name": STAGE_NAME, "attempt_number": attempt["attempt_number"],
                    "stage_status": "blocked", "blocking_reason": reason,
                    "description": "The guide is not eligible for publication.",
                },
                "artifact_refs": [], "error": None,
                "metadata": {"idempotency_key": "stage-blocked:" + str(attempt["stage_run_id"])},
            }
            _append_event(connection, lease, event)
            connection.execute(
                """
                UPDATE private.oauth_investigation_stage_runs
                SET output_json=%s::jsonb,updated_at=clock_timestamp()
                WHERE id=%s AND run_id=%s AND stage_name=%s
                """,
                (json.dumps(output, separators=(",", ":")), attempt["stage_run_id"],
                 lease.run_id, STAGE_NAME),
            )

    def _persist_failure(
        self, lease: WorkerLease, attempt: dict[str, Any], code: str
    ) -> None:
        now = datetime.now(timezone.utc)
        with self.repository.fenced_transaction(lease) as connection:
            row = connection.execute(
                """
                SELECT status FROM private.oauth_investigation_stage_runs
                WHERE id=%s AND run_id=%s AND stage_name=%s FOR UPDATE
                """,
                (attempt["stage_run_id"], lease.run_id, STAGE_NAME),
            ).fetchone()
            if row is None or row[0] is not None:
                raise GuidePublicationError("publication_stage_not_writable")
            event = {
                "event_id": str(uuid4()), "event_version": "1.0",
                "event_type": "stage.failed", "event_timestamp": _timestamp(now),
                "run_id": str(lease.run_id), "trace_id": str(attempt["trace_id"]),
                "stage_run_id": str(attempt["stage_run_id"]),
                "parent_event_id": str(attempt["started_event_id"]), "sequence_number": 1,
                "producer": {"producer_type": "deterministic_service",
                             "producer_name": STAGE_NAME, "producer_version": "1.0"},
                "payload": {
                    "stage_name": STAGE_NAME, "attempt_number": attempt["attempt_number"],
                    "stage_status": "failed", "failure_reason": code,
                    "failed_at": _timestamp(now), "retry_eligible": True,
                },
                "artifact_refs": [],
                "error": {
                    "error_id": str(uuid4()), "error_code": code,
                    "error_category": "internal_error",
                    "message": "Guide publication could not be completed.",
                    "retryable": True, "retry_after_seconds": None, "http_status": None,
                    "failed_component": STAGE_NAME, "details": {},
                },
                "metadata": {"idempotency_key": "stage-failed:" + str(attempt["stage_run_id"])},
            }
            _append_event(connection, lease, event)
            output = {
                "contract_version": OUTPUT_CONTRACT,
                "publication_status": "failed", "error_code": code,
            }
            connection.execute(
                """
                UPDATE private.oauth_investigation_stage_runs
                SET output_json=%s::jsonb,updated_at=clock_timestamp()
                WHERE id=%s AND run_id=%s AND stage_name=%s
                """,
                (json.dumps(output, separators=(",", ":")), attempt["stage_run_id"],
                 lease.run_id, STAGE_NAME),
            )
