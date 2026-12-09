"""API 6–8 route validation and exact response-shape tests."""

import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from oauth_investigation_api.app import create_app
from oauth_investigation_api.api6_8_repository import (
    GuideNotFoundError,
    GuideVersionNotFoundError,
    InvestigationNotFoundError,
)

INVESTIGATION_ID = "2e4aaf63-74df-4ad2-ae8a-1d40d4e3d101"
VERSION_ID = "3e4aaf63-74df-4ad2-ae8a-1d40d4e3d102"


class FakeApi6To8Repository:
    calls = []

    def __init__(self, database_url, **kwargs):
        self.database_url = database_url

    def get_latest_guide(self, investigation_id):
        type(self).calls.append(("latest", str(investigation_id)))
        if str(investigation_id).endswith("0001"):
            raise InvestigationNotFoundError
        if str(investigation_id).endswith("0002"):
            raise GuideNotFoundError
        return {
            "investigation_id": str(investigation_id),
            "guide_version_id": VERSION_ID,
            "version_number": 2,
            "schema_version": "1.0",
            "guide_status": "published",
            "readiness_score": 85,
            "readiness_breakdown": {},
            "content_hash": "a" * 64,
            "published_at": "2026-12-08T00:00:00Z",
            "validated_at": None,
            "validation_report": None,
            "change_summary": {
                "kind": "revision",
                "previous_version_number": 1,
                "changed_sections": ["readiness"],
            },
        }

    def list_guide_versions(self, investigation_id, *, limit, offset):
        type(self).calls.append(("history", str(investigation_id), limit, offset))
        if str(investigation_id).endswith("0001"):
            raise InvestigationNotFoundError
        return {
            "investigation_id": str(investigation_id),
            "versions": [],
            "pagination": {
                "limit": limit, "offset": offset, "total": 0, "has_more": False,
            },
        }

    def get_guide_version(self, guide_version_id):
        type(self).calls.append(("version", str(guide_version_id)))
        if str(guide_version_id).endswith("0001"):
            raise GuideVersionNotFoundError
        return {
            "investigation_id": INVESTIGATION_ID,
            "guide_version_id": str(guide_version_id),
            "source_run_id": "4e4aaf63-74df-4ad2-ae8a-1d40d4e3d103",
            "version_number": 1,
            "schema_version": "1.0",
            "guide_status": "published",
            "readiness_score": None,
            "readiness_breakdown": {},
            "content_hash": "b" * 64,
            "published_at": "2026-12-08T00:00:00Z",
            "validated_at": None,
            "validation_report": None,
            "change_summary": {
                "kind": "initial",
                "previous_version_number": None,
                "changed_sections": ["application"],
            },
            "guide_json": {
                "schema_version": "1.0",
                "application": {},
                "scenario": {},
                "managed_auth": {},
                "overview": {},
                "readiness": {},
                "estimates": {},
                "prerequisites": [],
                "oauth_configuration": {},
                "setup_steps": [],
                "approval": {},
                "blockers": [],
                "agent_vs_human": {},
                "testing": {},
                "sources": [],
                "evidence_summary": {},
                "limitations": [],
                "metadata": {},
            },
        }


class Api6To8RouteIntegrationTests(unittest.TestCase):
    def setUp(self):
        FakeApi6To8Repository.calls = []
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
            "oauth_investigation_api.api6_8_router.Api6To8Repository",
            FakeApi6To8Repository,
        )

    def test_api6_latest_guide_metadata_has_exact_keys_and_no_guide_json(self):
        with self._fake():
            response = self.client.get(
                f"/api/v1/investigations/{INVESTIGATION_ID}/guide"
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {
            "investigation_id", "guide_version_id", "version_number",
            "schema_version", "guide_status", "readiness_score",
            "readiness_breakdown", "content_hash", "published_at",
            "validated_at", "validation_report", "change_summary",
        })
        self.assertNotIn("guide_json", response.json())

    def test_api7_defaults_and_explicit_pagination(self):
        with self._fake():
            default = self.client.get(
                f"/api/v1/investigations/{INVESTIGATION_ID}/guide-versions"
            )
            explicit = self.client.get(
                f"/api/v1/investigations/{INVESTIGATION_ID}/guide-versions?limit=7&offset=3"
            )
        self.assertEqual(default.status_code, 200)
        self.assertEqual(default.json()["pagination"], {
            "limit": 20, "offset": 0, "total": 0, "has_more": False,
        })
        self.assertEqual(explicit.status_code, 200)
        self.assertEqual(FakeApi6To8Repository.calls[-1], (
            "history", INVESTIGATION_ID, 7, 3,
        ))

    def test_api7_rejects_unknown_duplicate_and_invalid_query_parameters(self):
        for query in (
            "extra=1", "limit=2&limit=3", "limit=0", "limit=101",
            "offset=-1", "limit=abc", "offset=1.5",
        ):
            with self.subTest(query=query):
                response = self.client.get(
                    f"/api/v1/investigations/{INVESTIGATION_ID}/guide-versions?{query}"
                )
                self.assertEqual(response.status_code, 422)

    def test_api6_and_api7_distinguish_missing_investigation(self):
        with self._fake():
            latest = self.client.get(
                "/api/v1/investigations/00000000-0000-0000-0000-000000000001/guide"
            )
            history = self.client.get(
                "/api/v1/investigations/00000000-0000-0000-0000-000000000001/guide-versions"
            )
            missing_guide = self.client.get(
                "/api/v1/investigations/00000000-0000-0000-0000-000000000002/guide"
            )
        self.assertEqual(latest.status_code, 404)
        self.assertEqual(latest.json()["error"]["code"], "investigation_not_found")
        self.assertEqual(history.json()["error"]["code"], "investigation_not_found")
        self.assertEqual(missing_guide.json()["error"]["code"], "guide_not_found")

    def test_api8_returns_complete_persisted_18_property_json(self):
        with self._fake():
            response = self.client.get(f"/api/v1/guide-versions/{VERSION_ID}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["guide_json"]), 18)
        self.assertEqual(set(response.json()), {
            "investigation_id", "guide_version_id", "source_run_id",
            "version_number", "schema_version", "guide_status",
            "readiness_score", "readiness_breakdown", "content_hash",
            "published_at", "validated_at", "validation_report",
            "change_summary", "guide_json",
        })

    def test_api8_unknown_version_returns_registered_error(self):
        with self._fake():
            response = self.client.get(
                "/api/v1/guide-versions/00000000-0000-0000-0000-000000000001"
            )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "guide_version_not_found")

    def test_api6_and_api8_reject_query_parameters(self):
        with self._fake():
            a = self.client.get(
                f"/api/v1/investigations/{INVESTIGATION_ID}/guide?unexpected=1"
            )
            b = self.client.get(f"/api/v1/guide-versions/{VERSION_ID}?unexpected=1")
        self.assertEqual(a.status_code, 422)
        self.assertEqual(b.status_code, 422)

    def test_malformed_uuid_returns_validation_error(self):
        response = self.client.get("/api/v1/guide-versions/not-a-uuid")
        self.assertEqual(response.status_code, 422)

    def test_missing_database_configuration_returns_safe_503(self):
        with patch.dict(os.environ, {}, clear=True):
            context = TestClient(create_app())
            with context as client:
                client.headers.update({"Authorization": "Bearer " + "A" * 43})
                response = client.get(
                    f"/api/v1/investigations/{INVESTIGATION_ID}/guide"
                )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "service_unavailable")


if __name__ == "__main__":
    unittest.main()
