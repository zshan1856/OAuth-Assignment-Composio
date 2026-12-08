"""API 2 HTTP contract tests with a synthetic repository."""

import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from oauth_investigation_api.app import create_app


INVESTIGATION_ID = "d4f5e0d2-79bb-4c4b-8a66-18e8c2f5b10a"
CURSOR_KEY = "test-only-api2-cursor-signing-key-32-bytes"


class FakeApi2Repository:
    last_kwargs = None

    def __init__(self, database_url, **kwargs):
        self.database_url = database_url
        self.kwargs = kwargs

    def list_investigations(self, **kwargs):
        type(self).last_kwargs = kwargs
        return {
            "items": [
                {
                    "investigation_id": INVESTIGATION_ID,
                    "application_id": None,
                    "application": None,
                    "investigation_status": "queued",
                    "created_at": "2026-12-08T00:00:00Z",
                    "latest_run": {
                        "run_id": "a4f5e0d2-79bb-4c4b-8a66-18e8c2f5b10a",
                        "run_number": 1,
                        "status": "queued",
                    },
                    "published_guide": None,
                }
            ],
            "pagination": {
                "limit": kwargs["limit"],
                "next_cursor": None,
                "has_more": False,
            },
        }


class Api2RouteIntegrationTests(unittest.TestCase):
    def setUp(self):
        FakeApi2Repository.last_kwargs = None
        self.env = patch.dict(
            os.environ,
            {
                "DATABASE_URL": "postgresql://oauth_api:test@localhost/test",
                "OAUTH_CURSOR_SIGNING_KEY": CURSOR_KEY,
            },
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.context = TestClient(create_app())
        self.client = self.context.__enter__()
        self.client.headers.update({"Authorization": "Bearer " + "A" * 43})
        self.addCleanup(self.context.__exit__, None, None, None)

    def test_list_route_returns_exact_item_and_pagination_shape(self):
        with patch(
            "oauth_investigation_api.api2_router.Api2Repository",
            FakeApi2Repository,
        ):
            response = self.client.get("/api/v1/investigations?limit=10")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(set(payload), {"items", "pagination"})
        self.assertEqual(
            set(payload["items"][0]),
            {
                "investigation_id", "application_id", "application",
                "investigation_status", "created_at", "latest_run",
                "published_guide",
            },
        )
        self.assertEqual(
            set(payload["items"][0]["latest_run"]),
            {"run_id", "run_number", "status"},
        )
        self.assertEqual(
            payload["pagination"],
            {"limit": 10, "next_cursor": None, "has_more": False},
        )

    def test_filters_are_trimmed_and_forwarded(self):
        with patch(
            "oauth_investigation_api.api2_router.Api2Repository",
            FakeApi2Repository,
        ):
            response = self.client.get(
                "/api/v1/investigations?status=completed&q=%20%20Slack%20&limit=5"
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            FakeApi2Repository.last_kwargs,
            {
                "status": "completed",
                "query": "Slack",
                "limit": 5,
                "cursor": None,
            },
        )

    def test_unknown_query_parameter_is_rejected(self):
        response = self.client.get("/api/v1/investigations?unexpected=value")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")

    def test_duplicate_query_parameter_is_rejected(self):
        response = self.client.get(
            "/api/v1/investigations?status=queued&status=failed"
        )
        self.assertEqual(response.status_code, 422)

    def test_invalid_status_and_limit_are_rejected(self):
        for query in ("status=unknown", "limit=0", "limit=101"):
            with self.subTest(query=query):
                response = self.client.get(f"/api/v1/investigations?{query}")
                self.assertEqual(response.status_code, 422)

    def test_cursor_requires_limit(self):
        response = self.client.get("/api/v1/investigations?cursor=abc")
        self.assertEqual(response.status_code, 422)

    def test_missing_cursor_signing_key_returns_safe_503_for_paged_request(self):
        with patch.dict(os.environ, {"OAUTH_CURSOR_SIGNING_KEY": ""}):
            context = TestClient(create_app())
            with context:
                response = context.get("/api/v1/investigations?limit=10", headers={"Authorization": "Bearer " + "A" * 43})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "service_unavailable")

    def test_missing_database_configuration_returns_safe_503(self):
        with patch.dict(os.environ, {}, clear=True):
            context = TestClient(create_app())
            with context:
                response = context.get("/api/v1/investigations", headers={"Authorization": "Bearer " + "A" * 43})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "service_unavailable")


if __name__ == "__main__":
    unittest.main()
