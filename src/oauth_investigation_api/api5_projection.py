"""Contract-frozen public projection and redaction for API 5 run events.

This module is the only supported conversion path from persisted event rows to
public event JSON. Unknown event types or malformed envelope fields fail closed.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError


EVENT_TYPES = frozenset({
    "investigation.created", "investigation.started",
    "investigation.needs_review", "investigation.completed",
    "investigation.partial", "investigation.failed", "investigation.cancelled",
    "stage.started", "stage.completed", "stage.needs_review", "stage.blocked",
    "stage.failed", "stage.skipped",
    "component.started", "component.completed", "component.failed",
    "source.discovered", "source.retrieved", "source.partially_retrieved",
    "source.inaccessible", "source.failed",
    "evidence.claim_created", "evidence.claim_updated",
    "evidence.claim_conflict_detected",
    "test.started", "test.completed", "test.failed", "test.skipped",
    "artifact.created", "artifact.validated", "artifact.rejected",
    "review.required", "review.completed", "review.dismissed",
    "investigation.warning", "investigation.error",
    "execution.retry_scheduled", "execution.retry_started",
})
assert len(EVENT_TYPES) == 38

STAGE_NAMES = frozenset({
    "application_resolution", "documentation_discovery", "managed_oauth_lookup",
    "evidence_extraction", "test_planning", "browser_execution",
    "guide_composition", "guide_validation", "guide_publication",
})
PRODUCER_TYPES = frozenset({
    "orchestrator", "ai_agent", "deterministic_service", "browser_automation",
})
ERROR_MESSAGES = {
    "input_validation_error": "The investigation input could not be validated.",
    "application_resolution_error": "The application identity could not be resolved.",
    "source_discovery_error": "A source discovery operation failed.",
    "source_retrieval_error": "A source retrieval operation failed.",
    "managed_auth_lookup_error": "The managed OAuth lookup could not be completed.",
    "evidence_extraction_error": "Evidence could not be extracted.",
    "agent_execution_error": "An analysis operation could not be completed.",
    "browser_execution_error": "A browser test could not be completed.",
    "rate_limit_error": "A dependency rate limit prevented this operation.",
    "provider_unavailable": "A required provider is temporarily unavailable.",
    "schema_validation_error": "An internal result did not pass validation.",
    "database_error": "A data operation could not be completed.",
    "internal_error": "An internal operation could not be completed.",
}
ERROR_CATEGORIES = frozenset(ERROR_MESSAGES)
PAYLOAD_KEYS = {
    "investigation.created": (),
    "investigation.started": ("execution_mode",),
    "investigation.needs_review": (),
    "investigation.completed": ("usage",),
    "investigation.partial": ("usage",),
    "investigation.failed": ("usage",),
    "investigation.cancelled": (),
    "stage.started": ("stage_name", "attempt_number", "execution_reason"),
    "stage.completed": ("stage_name", "attempt_number", "stage_status", "duration_ms"),
    "stage.needs_review": ("stage_name", "attempt_number", "stage_status"),
    "stage.blocked": ("stage_name", "attempt_number", "stage_status"),
    "stage.failed": ("stage_name", "attempt_number", "stage_status", "retry_eligible"),
    "stage.skipped": ("stage_name", "stage_status"),
    "component.started": ("component_type", "attempt_number", "execution_reason"),
    "component.completed": ("component_type", "attempt_number", "execution_status", "duration_ms"),
    "component.failed": ("component_type", "attempt_number", "execution_status", "duration_ms", "retry_eligible"),
    "source.discovered": ("authority",),
    "source.retrieved": ("retrieval_status", "http_status", "content_type"),
    "source.partially_retrieved": (),
    "source.inaccessible": (),
    "source.failed": (),
    "evidence.claim_created": ("evidence_level", "confidence"),
    "evidence.claim_updated": ("verification",),
    "evidence.claim_conflict_detected": (),
    "test.started": (),
    "test.completed": ("execution_status", "duration_ms"),
    "test.failed": (),
    "test.skipped": (),
    "artifact.created": (),
    "artifact.validated": (),
    "artifact.rejected": (),
    "review.required": ("review_type",),
    "review.completed": ("review_type",),
    "review.dismissed": (),
    "investigation.warning": (),
    "investigation.error": (),
    "execution.retry_scheduled": (
        "retry_target_type", "attempt_number", "next_attempt_number",
        "delay_seconds", "maximum_attempts",
    ),
    "execution.retry_started": ("retry_target_type", "attempt_number"),
}
ENUMS = {
    "execution_mode": frozenset({"initial", "resume", "retry"}),
    "execution_reason": frozenset({"initial", "retry", "resume", "manual_rerun"}),
    "stage_status": frozenset({"completed", "needs_review", "blocked", "failed", "skipped"}),
    "component_type": frozenset({"ai_agent", "deterministic_service"}),
    "authority": frozenset({"official", "third_party", "community", "unknown"}),
    "retrieval_status": frozenset({"retrieved"}),
    "evidence_level": frozenset({
        "confirmed_through_testing", "official_documentation", "inferred", "unknown",
    }),
    "confidence": frozenset({"high", "medium", "low"}),
    "verification": frozenset({
        "verified", "not_verified", "partially_verified", "conflicting", "not_applicable",
    }),
    "review_type": frozenset({
        "application_identity", "scenario_clarification", "evidence_conflict",
        "missing_information", "browser_intervention", "safety_confirmation", "other",
    }),
    "retry_target_type": frozenset({"component", "stage"}),
}
_MIME = re.compile(r"^[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+$")
_ERROR_ID = "error_id"
_EVENT_FIELDS = {
    "event_id", "event_version", "event_type", "event_timestamp", "run_id",
    "trace_id", "stage_run_id", "parent_event_id", "sequence_number",
    "producer", "payload", "artifact_refs", "error", "metadata",
}


class EventProjectionError(ValueError):
    """A persisted event cannot be safely represented by the frozen public contract."""


class PublicModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PublicProducer(PublicModel):
    producer_type: str
    producer_name: str
    producer_version: str


class PublicError(PublicModel):
    error_id: UUID | None
    error_category: str
    message: str
    retryable: bool
    retry_after_seconds: int | None


class PublicEvent(PublicModel):
    event_id: UUID
    event_version: str = Field(min_length=1, max_length=64)
    event_type: str
    event_timestamp: str
    run_id: UUID
    trace_id: UUID
    stage_run_id: UUID | None
    parent_event_id: UUID | None
    sequence_number: int = Field(gt=0)
    producer: PublicProducer
    payload: dict[str, Any]
    artifact_refs: list[Any]
    error: PublicError | None
    metadata: dict[str, Any]


class PublicPagination(PublicModel):
    after_sequence: int = Field(ge=0)
    limit: int = Field(ge=1, le=500)
    last_sequence_number: int = Field(ge=0)
    has_more: bool


class PublicEventHistory(PublicModel):
    run_id: UUID
    events: list[PublicEvent]
    pagination: PublicPagination


def _uuid(value: Any, *, nullable: bool = False) -> UUID | None:
    if value is None and nullable:
        return None
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise EventProjectionError from None


def _timestamp(value: Any) -> str:
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
        return parsed.astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError):
        raise EventProjectionError from None


def _positive_int(value: Any) -> bool:
    return type(value) is int and value > 0


def _bounded_int(value: Any, minimum: int, maximum: int) -> bool:
    return type(value) is int and minimum <= value <= maximum


_USAGE_COUNTS = (
    "calls", "input_tokens", "cached_input_tokens", "output_tokens",
    "total_tokens", "web_search_calls",
)
_MODEL_NAME = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


def _project_usage_counts(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    counts: dict[str, Any] = {}
    for key in _USAGE_COUNTS:
        item = value.get(key)
        if not _bounded_int(item, 0, 10**10):
            return None
        counts[key] = item
    cost = value.get("estimated_cost_usd")
    if type(cost) not in (int, float) or not 0 <= cost <= 10_000:
        return None
    counts["estimated_cost_usd"] = round(float(cost), 6)
    return counts


def _project_usage(value: Any) -> dict[str, Any] | None:
    """Token counts and estimated cost for a run; anything malformed is dropped."""
    totals = _project_usage_counts(value)
    if totals is None:
        return None
    stages = value.get("by_stage")
    by_stage: dict[str, Any] = {}
    if isinstance(stages, dict):
        for name, counts in stages.items():
            projected = _project_usage_counts(counts)
            if isinstance(name, str) and name in STAGE_NAMES and projected is not None:
                by_stage[name] = projected
    def models(key: str) -> list[str]:
        items = value.get(key)
        return sorted({
            item for item in items if isinstance(item, str) and _MODEL_NAME.fullmatch(item)
        })[:10] if isinstance(items, list) else []
    as_of = value.get("prices_as_of")
    return {
        **totals,
        "cost_is_estimate": True,
        "prices_as_of": as_of if isinstance(as_of, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of) else None,
        "models": models("models"),
        "unpriced_models": models("unpriced_models"),
        "by_stage": by_stage,
    }


def _project_payload(event_type: str, stored: Any) -> dict[str, Any]:
    if not isinstance(stored, dict):
        raise EventProjectionError
    result: dict[str, Any] = {}
    for key in PAYLOAD_KEYS[event_type]:
        value = stored.get(key)
        if key in ENUMS:
            if isinstance(value, str) and value in ENUMS[key]:
                result[key] = value
        elif key == "stage_name":
            if isinstance(value, str) and value in STAGE_NAMES:
                result[key] = value
        elif key in {"attempt_number", "next_attempt_number", "maximum_attempts"}:
            if _positive_int(value):
                result[key] = value
        elif key == "duration_ms":
            if _bounded_int(value, 0, 86_400_000):
                result[key] = value
        elif key == "retry_eligible":
            if type(value) is bool:
                result[key] = value
        elif key == "execution_status":
            expected = {
                "component.completed": "completed",
                "component.failed": "failed",
                "test.completed": "completed",
            }.get(event_type)
            if isinstance(value, str) and value == expected:
                result[key] = value
        elif key == "http_status":
            if _bounded_int(value, 100, 599):
                result[key] = value
        elif key == "content_type":
            if isinstance(value, str) and _MIME.fullmatch(value):
                result[key] = value
        elif key == "delay_seconds":
            if _bounded_int(value, 0, 86_400):
                result[key] = value
        elif key == "usage":
            usage = _project_usage(value)
            if usage is not None:
                result[key] = usage

    if event_type == "execution.retry_scheduled":
        if not (
            "attempt_number" in result
            and "next_attempt_number" in result
            and result["next_attempt_number"] > result["attempt_number"]
            and "maximum_attempts" in result
            and result["maximum_attempts"] >= result["next_attempt_number"]
        ):
            for key in ("attempt_number", "next_attempt_number", "maximum_attempts"):
                result.pop(key, None)
    return result


def _project_error(stored: Any) -> dict[str, Any] | None:
    if stored is None:
        return None
    if not isinstance(stored, dict):
        stored = {}
    category = stored.get("error_category")
    if not isinstance(category, str) or category not in ERROR_CATEGORIES:
        category = "internal_error"
    raw_error_id = stored.get(_ERROR_ID)
    try:
        error_id = UUID(str(raw_error_id)) if raw_error_id is not None else None
    except (ValueError, TypeError, AttributeError):
        error_id = None
    retryable = stored.get("retryable")
    if type(retryable) is not bool:
        retryable = False
    retry_after = stored.get("retry_after_seconds")
    if not _bounded_int(retry_after, 0, 86_400):
        retry_after = None
    return {
        "error_id": error_id,
        "error_category": category,
        "message": ERROR_MESSAGES[category],
        "retryable": retryable,
        "retry_after_seconds": retry_after,
    }


def project_event(row: dict[str, Any]) -> dict[str, Any]:
    """Return a validated 14-property public event or fail closed."""
    if not isinstance(row, dict) or not _EVENT_FIELDS.issubset(row):
        raise EventProjectionError
    event_type = row.get("event_type")
    if not isinstance(event_type, str) or event_type not in EVENT_TYPES:
        raise EventProjectionError
    version = row.get("event_version")
    if not isinstance(version, str) or not version.strip() or len(version) > 64:
        raise EventProjectionError
    producer = row.get("producer")
    if not isinstance(producer, dict):
        raise EventProjectionError
    producer_type = producer.get("producer_type")
    if not isinstance(producer_type, str) or producer_type not in PRODUCER_TYPES:
        raise EventProjectionError
    public = {
        "event_id": _uuid(row.get("event_id")),
        "event_version": version,
        "event_type": event_type,
        "event_timestamp": _timestamp(row.get("event_timestamp")),
        "run_id": _uuid(row.get("run_id")),
        "trace_id": _uuid(row.get("trace_id")),
        "stage_run_id": _uuid(row.get("stage_run_id"), nullable=True),
        "parent_event_id": _uuid(row.get("parent_event_id"), nullable=True),
        "sequence_number": row.get("sequence_number"),
        "producer": {
            "producer_type": producer_type,
            "producer_name": producer_type,
            "producer_version": "public-v1",
        },
        "payload": _project_payload(event_type, row.get("payload")),
        "artifact_refs": [],
        "error": _project_error(row.get("error")),
        "metadata": {},
    }
    try:
        return PublicEvent.model_validate(public).model_dump(mode="json")
    except ValidationError:
        raise EventProjectionError from None
