"""API 5 serializer/redaction contract tests across all frozen event types."""

import json
import unittest
from datetime import datetime, timezone
from uuid import UUID, uuid4

from oauth_investigation_api.api5_projection import (
    ERROR_MESSAGES,
    EVENT_TYPES,
    PAYLOAD_KEYS,
    EventProjectionError,
    project_event,
)


RUN_ID = UUID("d4f5e0d2-79bb-4c4b-8a66-18e8c2f5b10a")
TRACE_ID = UUID("a4f5e0d2-79bb-4c4b-8a66-18e8c2f5b10a")
SENTINEL = "API5-DO-NOT-LEAK-SENTINEL"


def base_row(event_type="investigation.created", **overrides):
    row = {
        "event_id": uuid4(),
        "event_version": "1.0",
        "event_type": event_type,
        "event_timestamp": datetime(2026, 12, 8, 1, 2, 3, tzinfo=timezone.utc),
        "run_id": RUN_ID,
        "trace_id": TRACE_ID,
        "stage_run_id": None,
        "parent_event_id": None,
        "sequence_number": 1,
        "producer": {
            "producer_type": "ai_agent",
            "producer_name": SENTINEL,
            "producer_version": SENTINEL,
        },
        "payload": {},
        "artifact_refs": [{"artifact_id": str(uuid4()), "url": SENTINEL}],
        "error": None,
        "metadata": {
            "idempotency_key": SENTINEL,
            "request_hash": SENTINEL,
            "lease_capability_digest": SENTINEL,
            "nested": {"secret": SENTINEL},
        },
    }
    row.update(overrides)
    return row


def valid_payload(event_type):
    values = {
        "stage_name": "application_resolution",
        "attempt_number": 1,
        "execution_reason": "initial",
        "stage_status": "completed",
        "duration_ms": 0,
        "retry_eligible": True,
        "component_type": "ai_agent",
        "execution_status": "completed" if event_type != "component.failed" else "failed",
        "authority": "official",
        "retrieval_status": "retrieved",
        "http_status": 200,
        "content_type": "application/json",
        "evidence_level": "official_documentation",
        "confidence": "high",
        "verification": "verified",
        "review_type": "missing_information",
        "retry_target_type": "stage",
        "next_attempt_number": 2,
        "delay_seconds": 0,
        "maximum_attempts": 3,
        "execution_mode": "initial",
    }
    if event_type == "test.completed":
        values["execution_status"] = "completed"
    return values


class Api5ProjectionTests(unittest.TestCase):
    def test_all_38_event_types_are_recognized_and_allowlisted(self):
        self.assertEqual(len(EVENT_TYPES), 38)
        for event_type in EVENT_TYPES:
            with self.subTest(event_type=event_type):
                payload = valid_payload(event_type)
                payload["unapproved"] = SENTINEL
                projected = project_event(base_row(event_type, payload=payload))
                self.assertEqual(set(projected), {
                    "event_id", "event_version", "event_type", "event_timestamp",
                    "run_id", "trace_id", "stage_run_id", "parent_event_id",
                    "sequence_number", "producer", "payload", "artifact_refs",
                    "error", "metadata",
                })
                self.assertEqual(
                    set(projected["payload"]),
                    set(PAYLOAD_KEYS[event_type]) & set(valid_payload(event_type)),
                )
                self.assertNotIn("unapproved", projected["payload"])

    def test_unknown_event_type_fails_closed(self):
        with self.assertRaises(EventProjectionError):
            project_event(base_row("future.event", payload={"secret": SENTINEL}))

    def test_invalid_producer_type_fails_closed(self):
        producer = {"producer_type": "unknown", "producer_name": SENTINEL, "producer_version": SENTINEL}
        with self.assertRaises(EventProjectionError):
            project_event(base_row(producer=producer))

    def test_producer_mapping_is_controlled_for_all_four_types(self):
        for producer_type in ("orchestrator", "ai_agent", "deterministic_service", "browser_automation"):
            with self.subTest(producer_type=producer_type):
                row = base_row(producer={
                    "producer_type": producer_type,
                    "producer_name": SENTINEL,
                    "producer_version": SENTINEL,
                })
                projected = project_event(row)
                self.assertEqual(projected["producer"], {
                    "producer_type": producer_type,
                    "producer_name": producer_type,
                    "producer_version": "public-v1",
                })

    def test_exact_envelope_ids_sequence_and_timestamp_are_preserved(self):
        event_id = uuid4()
        stage_id = uuid4()
        parent_id = uuid4()
        row = base_row(
            event_id=event_id,
            stage_run_id=stage_id,
            parent_event_id=parent_id,
            sequence_number=17,
        )
        projected = project_event(row)
        self.assertEqual(projected["event_id"], str(event_id))
        self.assertEqual(projected["run_id"], str(RUN_ID))
        self.assertEqual(projected["trace_id"], str(TRACE_ID))
        self.assertEqual(projected["stage_run_id"], str(stage_id))
        self.assertEqual(projected["parent_event_id"], str(parent_id))
        self.assertEqual(projected["sequence_number"], 17)
        self.assertEqual(projected["event_timestamp"], "2026-12-08T01:02:03+00:00")

    def test_metadata_artifacts_and_unknown_nested_fields_are_suppressed(self):
        row = base_row(
            "source.retrieved",
            payload={
                "retrieval_status": "retrieved",
                "http_status": 200,
                "content_type": "application/json",
                "source_url": f"https://user:pass@example.test/?token={SENTINEL}#{SENTINEL}",
                "nested": {"secret": SENTINEL},
                "excerpt": SENTINEL,
            },
        )
        projected = project_event(row)
        encoded = json.dumps(projected)
        self.assertEqual(projected["artifact_refs"], [])
        self.assertEqual(projected["metadata"], {})
        self.assertNotIn(SENTINEL, encoded)
        self.assertEqual(projected["payload"], {
            "retrieval_status": "retrieved",
            "http_status": 200,
            "content_type": "application/json",
        })

    def test_empty_payload_event_types_discard_all_stored_payload(self):
        empty_types = {name for name, keys in PAYLOAD_KEYS.items() if not keys}
        for event_type in empty_types:
            with self.subTest(event_type=event_type):
                projected = project_event(base_row(event_type, payload={"private": SENTINEL}))
                self.assertEqual(projected["payload"], {})

    def test_enum_and_scalar_validation_omits_invalid_values(self):
        row = base_row("stage.completed", payload={
            "stage_name": "not_a_stage",
            "attempt_number": True,
            "stage_status": "running",
            "duration_ms": -1,
            "secret": SENTINEL,
        })
        self.assertEqual(project_event(row)["payload"], {})

    def test_numeric_boundaries_and_boolean_type_are_strict(self):
        row = base_row("source.retrieved", payload={
            "retrieval_status": "retrieved",
            "http_status": 599,
            "content_type": "text/plain",
        })
        self.assertEqual(project_event(row)["payload"]["http_status"], 599)
        row["payload"]["http_status"] = 600
        self.assertNotIn("http_status", project_event(row)["payload"])
        row = base_row("stage.failed", payload={
            "stage_name": "application_resolution",
            "attempt_number": 1,
            "stage_status": "failed",
            "retry_eligible": 1,
        })
        self.assertNotIn("retry_eligible", project_event(row)["payload"])
        row["payload"]["retry_eligible"] = False
        self.assertIs(project_event(row)["payload"]["retry_eligible"], False)

    def test_mime_type_must_be_lowercase_token_pair(self):
        for content_type in ("Application/JSON", "text/html; charset=utf-8", "https://example.test", "image/png filename=x"):
            with self.subTest(content_type=content_type):
                row = base_row("source.retrieved", payload={
                    "retrieval_status": "retrieved",
                    "content_type": content_type,
                })
                self.assertNotIn("content_type", project_event(row)["payload"])

    def test_retry_schedule_cross_field_validation(self):
        row = base_row("execution.retry_scheduled", payload={
            "retry_target_type": "stage",
            "attempt_number": 2,
            "next_attempt_number": 2,
            "delay_seconds": 86400,
            "maximum_attempts": 3,
        })
        projected = project_event(row)["payload"]
        self.assertNotIn("attempt_number", projected)
        self.assertNotIn("next_attempt_number", projected)
        self.assertNotIn("maximum_attempts", projected)
        self.assertEqual(projected["delay_seconds"], 86400)

    def test_error_projection_maps_all_13_categories_to_fixed_messages(self):
        self.assertEqual(len(ERROR_MESSAGES), 13)
        for category, message in ERROR_MESSAGES.items():
            with self.subTest(category=category):
                error = {
                    "error_id": str(uuid4()),
                    "error_category": category,
                    "message": SENTINEL,
                    "error_code": SENTINEL,
                    "http_status": 500,
                    "failed_component": SENTINEL,
                    "details": {"secret": SENTINEL},
                    "retryable": True,
                    "retry_after_seconds": 86400,
                }
                projected = project_event(base_row(error=error))["error"]
                self.assertEqual(set(projected), {
                    "error_id", "error_category", "message", "retryable", "retry_after_seconds",
                })
                self.assertEqual(projected["message"], message)
                self.assertNotIn(SENTINEL, json.dumps(projected))

    def test_malformed_error_falls_back_and_null_stays_null(self):
        projected = project_event(base_row(error={
            "error_category": SENTINEL,
            "message": SENTINEL,
            "retryable": "true",
            "retry_after_seconds": "4",
        }))["error"]
        self.assertEqual(projected["error_category"], "internal_error")
        self.assertEqual(projected["message"], ERROR_MESSAGES["internal_error"])
        self.assertIsNone(projected["error_id"])
        self.assertFalse(projected["retryable"])
        self.assertIsNone(projected["retry_after_seconds"])
        self.assertIsNone(project_event(base_row(error=None))["error"])

    def test_retry_after_seconds_bounds(self):
        for value, expected in ((0, 0), (86400, 86400), (-1, None), (86401, None), (1.5, None), ("1", None), (True, None)):
            with self.subTest(value=value):
                projected = project_event(base_row(error={
                    "error_category": "database_error",
                    "retryable": True,
                    "retry_after_seconds": value,
                }))["error"]
                self.assertEqual(projected["retry_after_seconds"], expected)

    def test_invalid_envelope_fails_closed(self):
        for key, value in (
            ("event_version", ""),
            ("event_version", "x" * 65),
            ("sequence_number", 0),
            ("event_id", "not-a-uuid"),
            ("event_timestamp", "not-a-time"),
        ):
            row = base_row()
            row[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(EventProjectionError):
                project_event(row)


if __name__ == "__main__":
    unittest.main()
