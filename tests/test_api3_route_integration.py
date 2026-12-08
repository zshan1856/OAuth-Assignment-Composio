"""API 3 HTTP contract tests with a synthetic repository."""

import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from oauth_investigation_api.app import create_app


INVESTIGATION_ID = "d4f5e0d2-79bb-4c4b-8a66-18e8c2f5b10a"


class FakeApi3Repository:
    def __init__(self, database_url, **kwargs):
        self.database_url = database_url

    def get_investigation(self, investigation_id):
        return {
            "investigation_id": str(investigation_id),
            "application_id": None,
            "submitted_input": "Synthetic app",
            "submitted_url": None,
            "scenario_input": {},
            "created_at": "2026-12-08T00:00:00Z",
            "updated_at": "2026-12-08T00:00:00Z",
            "application": None,
            "investigation_status": "queued",
            "latest_run": {
                "run_id": "a4f5e0d2-79bb-4c4b-8a66-18e8c2f5b10a",
                "run_number": 1,
                "execution_mode": "initial",
                "status": "queued",
                "started_at": None,
                "completed_at": None,
                "last_event_sequence": 1,
                "current_stage": None,
            },
            "stage_progress": [],
            "pending_reviews": [],
            "published_guide": None,
        }


class Api3RouteIntegrationTests(unittest.TestCase):
    def setUp(self):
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

    def test_detail_route_returns_approved_top_level_shape(self):
        with patch(
            "oauth_investigation_api.api3_router.Api3Repository",
            FakeApi3Repository,
        ):
            response = self.client.get(
                f"/api/v1/investigations/{INVESTIGATION_ID}"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(response.json()),
            {
                "investigation_id", "application_id", "submitted_input",
                "submitted_url", "scenario_input", "created_at", "updated_at",
                "application", "investigation_status", "latest_run",
                "stage_progress", "pending_reviews", "published_guide",
            },
        )
        self.assertIsNone(response.json()["application"])
        self.assertEqual(response.json()["latest_run"]["run_number"], 1)

    def test_malformed_uuid_returns_validation_error(self):
        response = self.client.get("/api/v1/investigations/not-a-uuid")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")

    def test_missing_database_configuration_returns_safe_503(self):
        with patch.dict(os.environ, {}, clear=True):
            context = TestClient(create_app())
            with context as client:
                client.headers.update({"Authorization": "Bearer " + "A" * 43})
                response = client.get(
                    f"/api/v1/investigations/{INVESTIGATION_ID}"
                )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "service_unavailable")

    def test_missing_investigation_maps_to_404(self):
        from oauth_investigation_api.api3_repository import InvestigationNotFoundError

        class MissingRepository(FakeApi3Repository):
            def get_investigation(self, investigation_id):
                raise InvestigationNotFoundError

        with patch(
            "oauth_investigation_api.api3_router.Api3Repository",
            MissingRepository,
        ):
            response = self.client.get(
                f"/api/v1/investigations/{INVESTIGATION_ID}"
            )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "investigation_not_found")


if __name__ == "__main__":
    unittest.main()
