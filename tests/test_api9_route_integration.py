"""API 9 HTTP route and strict request contract tests."""

import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from oauth_investigation_api.app import create_app
from oauth_investigation_api.api9_repository import (
    ReviewAlreadyResolvedError,
    ReviewForbiddenError,
    ReviewIdempotencyConflictError,
    ReviewNotFoundError,
    ReviewValidationError,
)


INVESTIGATION_ID = "2e4aaf63-74df-4ad2-ae8a-1d40d4e3d101"
REVIEW_ID = "3e4aaf63-74df-4ad2-ae8a-1d40d4e3d102"


def success_snapshot(state="completed"):
    return {
        "investigation_id": INVESTIGATION_ID,
        "review_id": REVIEW_ID,
        "review_state": state,
        "recorded_at": "2026-12-08T00:00:00Z",
        "event_id": "4e4aaf63-74df-4ad2-ae8a-1d40d4e3d103",
        "sequence_number": 17,
        "investigation_status": "needs_review",
        "latest_run": {
            "run_id": "5e4aaf63-74df-4ad2-ae8a-1d40d4e3d104",
            "run_number": 1,
            "status": "needs_review",
            "last_sequence_number": 17,
            "started_at": "2026-12-08T00:00:00Z",
            "completed_at": None,
        },
    }


class FakeApi9Repository:
    calls = []
    error = None

    def __init__(self, database_url, **kwargs):
        self.database_url = database_url

    def respond_to_review(self, investigation_id, review_id, body, idempotency_key):
        type(self).calls.append(
            (str(investigation_id), str(review_id), body, idempotency_key)
        )
        if type(self).error:
            raise type(self).error
        return success_snapshot(
            "dismissed" if body.action == "dismiss" else "completed"
        )


class Api9RouteIntegrationTests(unittest.TestCase):
    def setUp(self):
        FakeApi9Repository.calls = []
        FakeApi9Repository.error = None
        env = patch.dict(
            os.environ,
            {"DATABASE_URL": "postgresql://oauth_api:test@localhost/test"},
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)
        context = TestClient(create_app())
        self.client = context.__enter__()
        self.client.headers.update({"Authorization": "Bearer " + "A" * 43})
        self.addCleanup(context.__exit__, None, None, None)

    def _fake(self):
        return patch(
            "oauth_investigation_api.api9_router.Api9Repository",
            FakeApi9Repository,
        )

    def test_complete_request_returns_exact_eight_field_snapshot(self):
        body = {
            "action": "complete",
            "response": {
                "submitted_inputs": {"scope": "read"},
                "resolution_summary": "Selected read-only access.",
            },
        }
        with self._fake():
            response = self.client.post(
                f"/api/v1/investigations/{INVESTIGATION_ID}/reviews/{REVIEW_ID}/response",
                json=body,
                headers={"Idempotency-Key": "api9-complete-test"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), success_snapshot())
        self.assertEqual(len(response.json()), 8)
        self.assertEqual(len(response.json()["latest_run"]), 6)
        self.assertEqual(FakeApi9Repository.calls[0][3], "api9-complete-test")

    def test_dismiss_requires_and_accepts_explicit_null_response(self):
        with self._fake():
            response = self.client.post(
                f"/api/v1/investigations/{INVESTIGATION_ID}/reviews/{REVIEW_ID}/response",
                json={"action": "dismiss", "response": None},
                headers={"Idempotency-Key": "api9-dismiss-test"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["review_state"], "dismissed")

    def test_missing_idempotency_header_is_validation_error(self):
        with self._fake():
            response = self.client.post(
                f"/api/v1/investigations/{INVESTIGATION_ID}/reviews/{REVIEW_ID}/response",
                json={"action": "dismiss", "response": None},
            )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")
        self.assertEqual(FakeApi9Repository.calls, [])

    def test_blank_idempotency_header_is_rejected(self):
        with self._fake():
            response = self.client.post(
                f"/api/v1/investigations/{INVESTIGATION_ID}/reviews/{REVIEW_ID}/response",
                json={"action": "dismiss", "response": None},
                headers={"Idempotency-Key": "  "},
            )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(FakeApi9Repository.calls, [])

    def test_unknown_top_level_and_nested_fields_are_rejected(self):
        requests = [
            {
                "action": "dismiss", "response": None, "decision": "read",
            },
            {
                "action": "complete",
                "response": {
                    "submitted_inputs": {"scope": "read"},
                    "resolution_summary": "Selected.",
                    "resolution": "selected_option",
                },
            },
        ]
        for body in requests:
            with self.subTest(body=body), self._fake():
                response = self.client.post(
                    f"/api/v1/investigations/{INVESTIGATION_ID}/reviews/{REVIEW_ID}/response",
                    json=body,
                    headers={"Idempotency-Key": "api9-invalid-body"},
                )
                self.assertEqual(response.status_code, 422)
        self.assertEqual(FakeApi9Repository.calls, [])

    def test_action_response_pair_and_strict_string_values(self):
        requests = [
            {"action": "complete", "response": None},
            {"action": "dismiss", "response": {}},
            {
                "action": "complete",
                "response": {
                    "submitted_inputs": {"scope": 7},
                    "resolution_summary": "Selected.",
                },
            },
            {
                "action": "complete",
                "response": {
                    "submitted_inputs": {"scope": "read"},
                    "resolution_summary": "   ",
                },
            },
        ]
        for body in requests:
            with self.subTest(body=body), self._fake():
                response = self.client.post(
                    f"/api/v1/investigations/{INVESTIGATION_ID}/reviews/{REVIEW_ID}/response",
                    json=body,
                    headers={"Idempotency-Key": "api9-invalid-pair"},
                )
                self.assertEqual(response.status_code, 422)
        self.assertEqual(FakeApi9Repository.calls, [])

    def test_malformed_path_uuid_is_validation_error(self):
        with self._fake():
            response = self.client.post(
                "/api/v1/investigations/not-a-uuid/reviews/not-a-uuid/response",
                json={"action": "dismiss", "response": None},
                headers={"Idempotency-Key": "api9-bad-uuid"},
            )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(FakeApi9Repository.calls, [])

    def test_registered_error_mapping(self):
        cases = [
            (ReviewValidationError, 422, "validation_error"),
            (ReviewIdempotencyConflictError, 409, "idempotency_conflict"),
            (ReviewAlreadyResolvedError, 409, "review_already_resolved"),
            (ReviewNotFoundError, 404, "review_not_found"),
            (ReviewForbiddenError, 403, "forbidden"),
        ]
        for error_type, status, code in cases:
            with self.subTest(error=error_type.__name__):
                FakeApi9Repository.error = error_type()
                with self._fake():
                    response = self.client.post(
                        f"/api/v1/investigations/{INVESTIGATION_ID}/reviews/{REVIEW_ID}/response",
                        json={"action": "dismiss", "response": None},
                        headers={"Idempotency-Key": "api9-map-error"},
                    )
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json()["error"]["code"], code)
                self.assertFalse(response.json()["error"]["retryable"])

    def test_missing_database_configuration_uses_500_not_503(self):
        with patch.dict(os.environ, {}, clear=True):
            context = TestClient(create_app())
            with context as client:
                client.headers.update({"Authorization": "Bearer " + "A" * 43})
                response = client.post(
                    f"/api/v1/investigations/{INVESTIGATION_ID}/reviews/{REVIEW_ID}/response",
                    json={"action": "dismiss", "response": None},
                    headers={"Idempotency-Key": "api9-no-database"},
                )
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["error"]["code"], "internal_error")
        self.assertFalse(response.json()["error"]["retryable"])


if __name__ == "__main__":
    unittest.main()
