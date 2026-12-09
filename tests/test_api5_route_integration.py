"""API 5 route validation and public response contract tests."""

import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from oauth_investigation_api.api5_projection import EventProjectionError
from oauth_investigation_api.app import create_app
from oauth_investigation_api.api5_repository import Api5Repository, RunNotFoundError


RUN_ID = "d4f5e0d2-79bb-4c4b-8a66-18e8c2f5b10a"


class FakeApi5Repository:
    last_call = None

    def __init__(self, database_url, **kwargs):
        self.database_url = database_url

    def get_run_events(self, run_id, **kwargs):
        type(self).last_call = (str(run_id), kwargs)
        if str(run_id) == "00000000-0000-0000-0000-000000000001":
            raise RunNotFoundError
        if str(run_id) == "00000000-0000-0000-0000-000000000002":
            raise EventProjectionError
        return {
            "run_id": str(run_id),
            "events": [],
            "pagination": {
                "after_sequence": kwargs["after_sequence"],
                "limit": kwargs["limit"],
                "last_sequence_number": kwargs["after_sequence"],
                "has_more": False,
            },
        }


class Api5RouteIntegrationTests(unittest.TestCase):
    def setUp(self):
        FakeApi5Repository.last_call = None
        self.env = patch.dict(
            os.environ,
            {"DATABASE_URL": "postgresql://oauth_api:test@localhost/test"},
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.context = TestClient(create_app())
        self.client = self.context.__enter__()
        self.client.headers.update({"Authorization": "Bearer " + "A" * 43})
        self.addCleanup(self.context.__exit__, None, None, None)

    def _fake(self):
        return patch(
            "oauth_investigation_api.api5_router.Api5Repository",
            FakeApi5Repository,
        )

    def test_default_query_values_and_empty_page_contract(self):
        with self._fake():
            response = self.client.get(f"/api/v1/runs/{RUN_ID}/events")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(FakeApi5Repository.last_call, (RUN_ID, {
            "after_sequence": 0, "limit": 100,
        }))
        self.assertEqual(response.json(), {
            "run_id": RUN_ID,
            "events": [],
            "pagination": {
                "after_sequence": 0,
                "limit": 100,
                "last_sequence_number": 0,
                "has_more": False,
            },
        })

    def test_explicit_query_values_are_forwarded(self):
        with self._fake():
            response = self.client.get(
                f"/api/v1/runs/{RUN_ID}/events?after_sequence=12&limit=500"
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(FakeApi5Repository.last_call[1], {
            "after_sequence": 12, "limit": 500,
        })

    def test_unknown_and_duplicate_query_parameters_are_rejected(self):
        for query in ("other=1", "limit=2&limit=3"):
            with self.subTest(query=query):
                response = self.client.get(f"/api/v1/runs/{RUN_ID}/events?{query}")
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["error"]["code"], "validation_error")

    def test_invalid_values_and_limits_are_rejected(self):
        for query in (
            "after_sequence=-1", "after_sequence=abc", "limit=0",
            "limit=501", "limit=1.5",
        ):
            with self.subTest(query=query):
                response = self.client.get(f"/api/v1/runs/{RUN_ID}/events?{query}")
                self.assertEqual(response.status_code, 422)

    def test_malformed_run_uuid_returns_validation_error(self):
        response = self.client.get("/api/v1/runs/not-a-uuid/events")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")

    def test_missing_run_uses_registered_run_not_found_error_envelope(self):
        with self._fake():
            response = self.client.get(
                "/api/v1/runs/00000000-0000-0000-0000-000000000001/events"
            )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(set(response.json()["error"]), {
            "code", "message", "details", "retryable", "request_id",
        })
        self.assertEqual(response.json()["error"]["code"], "run_not_found")

    def test_projection_failure_returns_sanitized_internal_error(self):
        with self._fake():
            response = self.client.get(
                "/api/v1/runs/00000000-0000-0000-0000-000000000002/events"
            )
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["error"]["code"], "internal_error")

    def test_repository_select_list_never_includes_idempotency_column(self):
        self.assertIn("event_id", Api5Repository.EVENT_COLUMNS)
        self.assertIn("metadata", Api5Repository.EVENT_COLUMNS)
        self.assertNotIn("idempotency_key", Api5Repository.EVENT_COLUMNS)
        self.assertNotIn("*", Api5Repository.EVENT_COLUMNS)

    def test_projection_failure_does_not_log_event_content(self):
        with self.assertNoLogs("oauth_investigation_api", level="INFO"):
            with self._fake():
                response = self.client.get(
                    "/api/v1/runs/00000000-0000-0000-0000-000000000002/events"
                )
        self.assertEqual(response.status_code, 500)

    def test_missing_database_configuration_returns_safe_503(self):
        with patch.dict(os.environ, {}, clear=True):
            context = TestClient(create_app())
            with context as client:
                client.headers.update({"Authorization": "Bearer " + "A" * 43})
                response = client.get(f"/api/v1/runs/{RUN_ID}/events")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "service_unavailable")


if __name__ == "__main__":
    unittest.main()
