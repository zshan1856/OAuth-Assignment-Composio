"""API 4 HTTP contract tests with a synthetic repository."""

import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from oauth_investigation_api.app import create_app


INVESTIGATION_ID = "d4f5e0d2-79bb-4c4b-8a66-18e8c2f5b10a"


class FakeApi4Repository:
    def __init__(self, database_url, **kwargs):
        self.database_url = database_url

    def get_latest_run(self, investigation_id):
        return {
            "investigation_id": str(investigation_id),
            "latest_run": None,
            "stage_progress": [],
        }


class Api4RouteIntegrationTests(unittest.TestCase):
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

    def test_latest_run_route_returns_exact_empty_run_shape(self):
        with patch(
            "oauth_investigation_api.api4_router.Api4Repository",
            FakeApi4Repository,
        ):
            response = self.client.get(
                f"/api/v1/investigations/{INVESTIGATION_ID}/runs/latest"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "investigation_id": INVESTIGATION_ID,
                "latest_run": None,
                "stage_progress": [],
            },
        )

    def test_malformed_investigation_uuid_returns_validation_error(self):
        response = self.client.get(
            "/api/v1/investigations/not-a-uuid/runs/latest"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")

    def test_missing_database_configuration_returns_safe_503(self):
        with patch.dict(os.environ, {}, clear=True):
            context = TestClient(create_app())
            with context as client:
                client.headers.update({"Authorization": "Bearer " + "A" * 43})
                response = client.get(
                    f"/api/v1/investigations/{INVESTIGATION_ID}/runs/latest"
                )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "service_unavailable")

    def test_missing_investigation_maps_to_404(self):
        from oauth_investigation_api.api4_repository import InvestigationNotFoundError

        class MissingRepository(FakeApi4Repository):
            def get_latest_run(self, investigation_id):
                raise InvestigationNotFoundError

        with patch(
            "oauth_investigation_api.api4_router.Api4Repository",
            MissingRepository,
        ):
            response = self.client.get(
                f"/api/v1/investigations/{INVESTIGATION_ID}/runs/latest"
            )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json()["error"]["code"],
            "investigation_not_found",
        )


if __name__ == "__main__":
    unittest.main()
