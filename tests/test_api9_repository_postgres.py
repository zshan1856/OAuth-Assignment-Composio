"""API 9 atomic review completion, dismissal and replay tests on PostgreSQL 17."""

import os
import unittest
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from oauth_investigation_api.api1_models import InvestigationCreateRequest
from oauth_investigation_api.api1_repository import Api1Repository
from oauth_investigation_api.capabilities import token_hash
from oauth_investigation_api.api9_models import ReviewResponseRequest
from oauth_investigation_api.api9_repository import (
    Api9Repository,
    ReviewAlreadyResolvedError,
    ReviewIdempotencyConflictError,
    ReviewValidationError,
    ReviewNotFoundError,
)


@unittest.skipUnless(os.environ.get("PGHOST"), "Disposable PostgreSQL CI service is not configured")
class Api9RepositoryPostgresTests(unittest.TestCase):
    def setUp(self):
        self.database_url = (
            f"postgresql://{os.environ.get('PGUSER', 'postgres')}:"
            f"{os.environ.get('PGPASSWORD', 'postgres')}@"
            f"{os.environ.get('PGHOST', 'localhost')}:"
            f"{os.environ.get('PGPORT', '5432')}/"
            f"{os.environ.get('PGDATABASE', 'oauth_validation')}"
        )

    def _connect_api(self, *args, **kwargs):
        connection = psycopg.connect(*args, **kwargs)
        connection.execute("SET SESSION AUTHORIZATION oauth_api")
        return connection

    def _create_review(self, *, stage_level=False, required=True, inputs=None):
        created = Api1Repository(
            self.database_url, connect=self._connect_api
        ).create_investigation(
            InvestigationCreateRequest(
                application_name=f"Synthetic API 9 fixture {uuid4()}",
                official_website_url="https://synthetic.example/",
            ),
            f"ci-api9-create-{uuid4()}",
            "A" * 43,
            package_version="0.1.0",
        )
        investigation_id = UUID(created["investigation_id"])
        run_id = UUID(created["run_id"])
        review_id = uuid4()
        stage_id = uuid4() if stage_level else None
        if inputs is None:
            inputs = [{
                "input_key": "scope",
                "input_type": "single_select",
                "required": required,
                "options": [
                    {"value": "read", "label": "Read-only"},
                    {"value": "write", "label": "Read and write"},
                ],
            }]
        review = {
            "review_id": str(review_id),
            "review_type": "configuration_choice",
            "status": "pending",
            "required_input": {"inputs": inputs},
            "context": {"can_continue_without_resolution": False},
            "created_at": "2026-12-08T00:00:00Z",
        }
        try:
            with psycopg.connect(self.database_url) as connection:
                now = connection.execute("SELECT clock_timestamp()").fetchone()[0]
                last_sequence = connection.execute(
                    "SELECT last_event_sequence FROM private.oauth_investigation_runs WHERE id=%s",
                    (run_id,),
                ).fetchone()[0]
                sequence = last_sequence + 1
                if stage_level:
                    connection.execute(
                        """
                        INSERT INTO private.oauth_investigation_stage_runs (
                            id, run_id, stage_name, attempt_number, status,
                            input_json, review_state, started_at, completed_at, updated_at
                        )
                        VALUES (%s, %s, 'application_resolution', 1, 'needs_review',
                                '{}'::jsonb, %s::jsonb, %s, %s, %s)
                        """,
                        (
                            stage_id, run_id, Jsonb({"reviews": [review]}),
                            now, now, now,
                        ),
                    )
                else:
                    connection.execute(
                        """
                        UPDATE private.oauth_investigation_runs
                        SET metadata=jsonb_set(
                                COALESCE(metadata, '{}'::jsonb),
                                '{review_state}', %s::jsonb, true
                            ),
                            status='needs_review',
                            last_event_sequence=%s,
                            updated_at=%s
                        WHERE id=%s
                        """,
                        (Jsonb({"reviews": [review]}), sequence, now, run_id),
                    )

                event_id = uuid4()
                connection.execute(
                    """
                    INSERT INTO private.oauth_investigation_events (
                        event_id, run_id, stage_run_id, sequence_number,
                        event_version, event_type, event_timestamp, trace_id,
                        producer, payload, artifact_refs, error, metadata,
                        idempotency_key
                    )
                    VALUES (
                        %s, %s, %s, %s, '1.0', 'review.required', %s, %s,
                        %s::jsonb, %s::jsonb, '[]'::jsonb, NULL, %s::jsonb, %s
                    )
                    """,
                    (
                        event_id, run_id, stage_id, sequence, now,
                        UUID(created["trace_id"]),
                        Jsonb({
                            "producer_type": "deterministic_service",
                            "producer_name": "api9-ci-fixture",
                            "producer_version": "1.0",
                        }),
                        Jsonb({
                            "review_id": str(review_id),
                            "review_type": "configuration_choice",
                            "title": "Choose access scope",
                            "prompt": "Select the access scope for this test.",
                            "required_input": {"inputs": inputs},
                        }),
                        Jsonb({"idempotency_key": f"api9-required:{review_id}"}),
                        f"api9-required:{review_id}",
                    ),
                )
                if stage_level:
                    connection.execute(
                        """
                        UPDATE private.oauth_investigation_runs
                        SET status='needs_review', last_event_sequence=%s, updated_at=%s
                        WHERE id=%s
                        """,
                        (sequence, now, run_id),
                    )
        except Exception:
            self._cleanup(investigation_id, run_id, stage_id)
            raise

        return investigation_id, run_id, review_id, stage_id

    def _cleanup(self, investigation_id, run_id, stage_id):
        with psycopg.connect(self.database_url) as connection:
            connection.execute(
                "DELETE FROM private.oauth_investigation_events WHERE run_id=%s",
                (run_id,),
            )
            if stage_id is not None:
                connection.execute(
                    "DELETE FROM private.oauth_investigation_stage_runs WHERE id=%s",
                    (stage_id,),
                )
            connection.execute(
                "DELETE FROM private.oauth_investigation_runs WHERE id=%s",
                (run_id,),
            )
            connection.execute(
                "DELETE FROM private.oauth_investigations WHERE id=%s",
                (investigation_id,),
            )

    def _repository(self):
        return Api9Repository(
            self.database_url, connect=self._connect_api,
            capability_hash=token_hash("A" * 43),
        )

    def _completion(self, submitted_inputs, summary="Selected access."):
        return ReviewResponseRequest.model_validate({
            "action": "complete",
            "response": {
                "submitted_inputs": submitted_inputs,
                "resolution_summary": summary,
            },
        })

    def test_completion_exact_snapshot_replay_and_conflicts(self):
        investigation_id, run_id, review_id, stage_id = self._create_review()
        try:
            repository = self._repository()
            body = self._completion({"scope": "read"}, "Selected read-only access.")
            response = repository.respond_to_review(
                investigation_id, review_id, body, "api9-complete-idem"
            )
            self.assertEqual(set(response), {
                "investigation_id", "review_id", "review_state", "recorded_at",
                "event_id", "sequence_number", "investigation_status", "latest_run",
            })
            self.assertEqual(set(response["latest_run"]), {
                "run_id", "run_number", "status", "last_sequence_number",
                "started_at", "completed_at",
            })
            self.assertEqual(response["review_state"], "completed")
            self.assertEqual(
                response["sequence_number"],
                response["latest_run"]["last_sequence_number"],
            )

            # Simulate the worker finishing the run after the response was
            # committed. A same-key replay must still return the saved snapshot.
            with psycopg.connect(self.database_url) as connection:
                connection.execute(
                    """
                    UPDATE private.oauth_investigation_runs
                    SET status='completed', completed_at=clock_timestamp(),
                        updated_at=clock_timestamp()
                    WHERE id=%s
                    """,
                    (run_id,),
                )

            replay = repository.respond_to_review(
                investigation_id, review_id, body, "api9-complete-idem"
            )
            self.assertEqual(replay, response)

            # A reused key with a different (even invalid) request is a 409,
            # not a validation error; it must be detected before answer validation.
            invalid_different_request = self._completion({"scope": "admin"})
            with self.assertRaises(ReviewIdempotencyConflictError):
                repository.respond_to_review(
                    investigation_id, review_id,
                    invalid_different_request, "api9-complete-idem",
                )

            with self.assertRaises(ReviewAlreadyResolvedError):
                repository.respond_to_review(
                    investigation_id, review_id, body, "api9-different-key"
                )

            with psycopg.connect(self.database_url) as connection:
                count = connection.execute(
                    """
                    SELECT count(*) FROM private.oauth_investigation_events
                    WHERE run_id=%s AND event_type='review.completed'
                    """,
                    (run_id,),
                ).fetchone()[0]
                self.assertEqual(count, 1)
        finally:
            self._cleanup(investigation_id, run_id, stage_id)

    def test_invalid_answer_does_not_consume_key_then_valid_answer_succeeds(self):
        investigation_id, run_id, review_id, stage_id = self._create_review()
        try:
            repository = self._repository()
            invalid = self._completion({"scope": "admin"})
            with self.assertRaises(ReviewValidationError):
                repository.respond_to_review(
                    investigation_id, review_id, invalid, "api9-reusable-key"
                )

            valid = self._completion({"scope": "read"}, "Selected read-only access.")
            response = repository.respond_to_review(
                investigation_id, review_id, valid, "api9-reusable-key"
            )
            self.assertEqual(response["review_state"], "completed")
        finally:
            self._cleanup(investigation_id, run_id, stage_id)

    def test_missing_required_unknown_key_and_unsupported_stored_type_are_rejected(self):
        cases = [
            (None, {}),
            (None, {"not_a_real_input": "read"}),
            ([], {}),
            ([{
                "input_key": "scope",
                "input_type": "text",
                "required": True,
                "options": [],
            }], {"scope": "read"}),
        ]
        for definitions, submitted in cases:
            with self.subTest(definitions=definitions, submitted=submitted):
                investigation_id, run_id, review_id, stage_id = self._create_review(
                    inputs=definitions if definitions is not None else None
                )
                try:
                    if definitions is None and submitted == {}:
                        body = self._completion({})
                    elif definitions is None:
                        body = self._completion(submitted)
                    else:
                        body = self._completion(submitted)
                    with self.assertRaises(ReviewValidationError):
                        self._repository().respond_to_review(
                            investigation_id, review_id, body,
                            f"api9-invalid-{uuid4()}",
                        )
                finally:
                    self._cleanup(investigation_id, run_id, stage_id)

    def test_optional_single_select_can_be_omitted(self):
        investigation_id, run_id, review_id, stage_id = self._create_review(required=False)
        try:
            body = self._completion(
                {}, "No optional selection was provided."
            )
            response = self._repository().respond_to_review(
                investigation_id, review_id, body, "api9-optional-input"
            )
            self.assertEqual(response["review_state"], "completed")
        finally:
            self._cleanup(investigation_id, run_id, stage_id)

    def test_multiple_single_select_inputs_derive_object_decision(self):
        definitions = [
            {
                "input_key": "scope", "input_type": "single_select",
                "required": True,
                "options": [{"value": "read", "label": "Read"}],
            },
            {
                "input_key": "region", "input_type": "single_select",
                "required": True,
                "options": [{"value": "global", "label": "Global"}],
            },
        ]
        investigation_id, run_id, review_id, stage_id = self._create_review(
            inputs=definitions
        )
        try:
            body = self._completion(
                {"scope": "read", "region": "global"},
                "Selected read-only access globally.",
            )
            response = self._repository().respond_to_review(
                investigation_id, review_id, body, "api9-multi-input"
            )
            self.assertEqual(response["review_state"], "completed")
            with psycopg.connect(self.database_url) as connection:
                payload = connection.execute(
                    """
                    SELECT payload->'decision', payload->'submitted_inputs'
                    FROM private.oauth_investigation_events
                    WHERE run_id=%s AND event_type='review.completed'
                    """,
                    (run_id,),
                ).fetchone()
                self.assertEqual(payload[0], {"scope": "read", "region": "global"})
                self.assertEqual(payload[1], {"scope": "read", "region": "global"})
        finally:
            self._cleanup(investigation_id, run_id, stage_id)

    def test_stage_level_review_can_be_dismissed(self):
        investigation_id, run_id, review_id, stage_id = self._create_review(
            stage_level=True, inputs=[]
        )
        try:
            body = ReviewResponseRequest.model_validate({
                "action": "dismiss", "response": None,
            })
            response = self._repository().respond_to_review(
                investigation_id, review_id, body, "api9-stage-dismiss"
            )
            self.assertEqual(response["review_state"], "dismissed")
            with psycopg.connect(self.database_url) as connection:
                event = connection.execute(
                    """
                    SELECT event_type, stage_run_id, payload->>'dismissal_reason'
                    FROM private.oauth_investigation_events
                    WHERE run_id=%s AND idempotency_key=%s
                    """,
                    (run_id, "api9-stage-dismiss"),
                ).fetchone()
                self.assertEqual(event, ("review.dismissed", stage_id, "user_cancelled"))
        finally:
            self._cleanup(investigation_id, run_id, stage_id)


    def test_authorized_investigation_cannot_be_paired_with_foreign_review_id(self):
        investigation_a, run_a, review_a, stage_a = self._create_review()
        investigation_b, run_b, review_b, stage_b = self._create_review()
        try:
            # Both investigations are visible to this workspace capability.
            # The review identifier must still belong to the investigation in
            # the request; a valid investigation ID cannot authorize another
            # investigation's review.
            with self.assertRaises(ReviewNotFoundError):
                self._repository().respond_to_review(
                    investigation_a,
                    review_b,
                    ReviewResponseRequest(action="dismiss", response=None),
                    f"api9-foreign-review-{uuid4()}",
                )
            with psycopg.connect(self.database_url) as connection:
                row = connection.execute(
                    """
                    SELECT status
                    FROM private.oauth_investigation_runs
                    WHERE id=%s
                    """,
                    (run_b,),
                ).fetchone()
            self.assertEqual(row, ("needs_review",))
        finally:
            self._cleanup(investigation_a, run_a, stage_a)
            self._cleanup(investigation_b, run_b, stage_b)


if __name__ == "__main__":
    unittest.main()
