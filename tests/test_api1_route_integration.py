"""API 1 route integration tests; database and DNS are synthetic/mocked."""
import os
import unittest
from unittest.mock import AsyncMock, patch
import psycopg
from fastapi.testclient import TestClient
from oauth_investigation_api.app import create_app

class FakeRepository:
    def __init__(self):
        self.calls = []
    def create_investigation(self, body, idempotency_key, workspace_token, *, package_version):
        self.calls.append((body, idempotency_key, workspace_token, package_version))
        return {"investigation_id":"d4f5e0d2-79bb-4c4b-8a66-18e8c2f5b10a","application_id":None,"run_id":"e5f6e1e3-89cc-4d5c-9b77-29f9d3a6c21b","trace_id":"f607f2f4-9add-4e6d-ac88-3a0ae4b7d32c","investigation_status":"queued","run_number":1,"created_at":"2026-12-07T12:00:00.000000Z"}

class Api1RouteIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"DATABASE_URL":"postgresql://oauth_api:test@localhost/test"}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.app = create_app()
        self.repo = FakeRepository()
        self.client_context = TestClient(self.app)
        self.client = self.client_context.__enter__()
        self.client.headers.update({"Authorization":"Bearer " + "A" * 43})
        self.addCleanup(self.client_context.__exit__, None, None, None)

    def request_body(self, **updates):
        body = {"application_name":"Example Application","official_website_url":"https://example.com/"}
        body.update(updates)
        return body

    def test_required_homepage_runs_dns_preflight_before_repository(self):
        async def preflight(hostname):
            self.assertEqual(hostname, "example.com")
            self.assertEqual(self.repo.calls, [])
        with patch("oauth_investigation_api.api1_router.preflight_public_hostname", new=preflight):
            with patch("oauth_investigation_api.api1_router.Api1Repository", return_value=self.repo):
                response = self.client.post("/api/v1/investigations", headers={"Idempotency-Key":"request-001"}, json=self.request_body())
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(response.json()["application_id"])
        self.assertEqual(set(response.json()), {"investigation_id","application_id","run_id","trace_id","investigation_status","run_number","created_at"})
        self.assertEqual(self.repo.calls[0][0].application_name, "Example Application")
        self.assertEqual(self.repo.calls[0][0].official_website_url, "https://example.com/")
        self.assertEqual(self.repo.calls[0][1], "request-001")

    def test_missing_or_invalid_homepage_is_rejected_before_repository(self):
        with patch("oauth_investigation_api.api1_router.Api1Repository") as repository:
            missing = self.client.post("/api/v1/investigations", headers={"Idempotency-Key":"request-002"}, json={"application_name":"Example"})
            invalid = self.client.post("/api/v1/investigations", headers={"Idempotency-Key":"request-003"}, json=self.request_body(official_website_url="http://example.com"))
        self.assertEqual(missing.status_code, 422)
        self.assertEqual(invalid.status_code, 422)
        repository.assert_not_called()

    def test_dns_policy_failure_returns_sanitized_422_and_skips_database(self):
        from oauth_investigation_api.api1_dns_preflight import Api1DnsPreflightError
        async def rejected(hostname):
            raise Api1DnsPreflightError("private_address")
        with patch("oauth_investigation_api.api1_router.preflight_public_hostname", new=rejected):
            with patch("oauth_investigation_api.api1_router.Api1Repository") as repository:
                response = self.client.post("/api/v1/investigations", headers={"Idempotency-Key":"request-004"}, json=self.request_body())
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")
        self.assertNotIn("private_address", response.text)
        repository.assert_not_called()

    def test_missing_or_blank_idempotency_key_is_422(self):
        missing = self.client.post("/api/v1/investigations", json=self.request_body())
        blank = self.client.post("/api/v1/investigations", headers={"Idempotency-Key":" "}, json=self.request_body())
        self.assertEqual(missing.status_code, 422)
        self.assertEqual(blank.status_code, 422)

    def test_database_connection_failure_returns_sanitized_503(self):
        class FailingRepository:
            def create_investigation(self, *args, **kwargs):
                raise psycopg.OperationalError("private-host and secret DSN")
        async def preflight(hostname):
            return None
        with patch("oauth_investigation_api.api1_router.preflight_public_hostname", new=preflight):
            with patch("oauth_investigation_api.api1_router.Api1Repository", return_value=FailingRepository()):
                response = self.client.post("/api/v1/investigations", headers={"Idempotency-Key":"request-005"}, json=self.request_body())
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "service_unavailable")
        self.assertNotIn("private-host", response.text)

if __name__ == "__main__":
    unittest.main()
