"""API 1 route integration tests; database and DNS are synthetic/mocked."""

import os
import unittest

import psycopg
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from oauth_investigation_api.app import create_app


class FakeRepository:
    def __init__(self, response=None):
        self.response = response or {
            "investigation_id": "d4f5e0d2-79bb-4c4b-8a66-18e8c2f5b10a",
            "application_id": None,
            "run_id": "e5f6e1e3-89cc-4d5c-9b77-29f9d3a6c21b",
            "trace_id": "f607f2f4-9add-4e6d-ac88-3a0ae4b7d32c",
            "investigation_status": "queued",
            "run_number": 1,
            "created_at": "2026-12-07T12:00:00.000000Z",
        }
        self.calls = []

    def create_investigation(self, body, idempotency_key, workspace_token, *, package_version):
        self.calls.append((body, idempotency_key, workspace_token, package_version))
        return self.response


class Api1RouteIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(
            os.environ,
            {"DATABASE_URL": "postgresql://oauth_api:test@localhost/test"},
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.app = create_app()
        self.repo = FakeRepository()
        self.app.dependency_overrides = {}
        self.client_context = TestClient(self.app)
        self.client = self.client_context.__enter__()
        self.client.headers.update({"Authorization": "Bearer " + "A" * 43})
        self.addCleanup(self.client_context.__exit__, None, None, None)

    def test_application_name_does_not_trigger_dns_preflight(self):
        with patch(
            "oauth_investigation_api.api1_router.preflight_public_hostname",
            new_callable=AsyncMock,
        ) as dns:
            with patch(
                "oauth_investigation_api.api1_router.Api1Repository",
                return_value=self.repo,
            ):
                response = self.client.post(
                    "/api/v1/investigations",
                    headers={"Idempotency-Key": "request-001"},
                    json={"application_input": "example.com"},
                )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["application_id"], None)
        self.assertEqual(set(response.json()), {
            "investigation_id", "application_id", "run_id", "trace_id",
            "investigation_status", "run_number", "created_at",
        })
        dns.assert_not_awaited()
        self.assertEqual(self.repo.calls[0][1], "request-001")
        self.assertEqual(self.repo.calls[0][2], "A" * 43)

    def test_explicit_https_url_runs_dns_preflight_before_repository(self):
        async def successful_preflight(hostname):
            self.assertEqual(hostname, "example.com")
            self.assertEqual(self.repo.calls, [])

        with patch(
            "oauth_investigation_api.api1_router.preflight_public_hostname",
            new=successful_preflight,
        ):
            with patch(
                "oauth_investigation_api.api1_router.Api1Repository",
                return_value=self.repo,
            ):
                response = self.client.post(
                    "/api/v1/investigations",
                    headers={"Idempotency-Key": "request-002"},
                    json={"application_input": "HTTPS://Example.com"},
                )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.repo.calls[0][0].application_input, "HTTPS://Example.com")

    def test_dns_policy_failure_returns_sanitized_422_and_skips_database(self):
        from oauth_investigation_api.api1_dns_preflight import Api1DnsPreflightError

        async def rejected_preflight(hostname):
            raise Api1DnsPreflightError("private_address")

        with patch(
            "oauth_investigation_api.api1_router.preflight_public_hostname",
            new=rejected_preflight,
        ):
            with patch(
                "oauth_investigation_api.api1_router.Api1Repository",
            ) as repository:
                response = self.client.post(
                    "/api/v1/investigations",
                    headers={"Idempotency-Key": "request-003"},
                    json={"application_input": "https://example.com"},
                )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")
        self.assertIsNone(response.json()["error"]["details"])
        self.assertFalse(response.json()["error"]["retryable"])
        self.assertNotIn("private_address", response.text)
        repository.assert_not_called()

    def test_missing_idempotency_key_is_422(self):
        response = self.client.post(
            "/api/v1/investigations",
            json={"application_input": "Notion"},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")

    def test_blank_idempotency_key_is_422(self):
        response = self.client.post(
            "/api/v1/investigations",
            headers={"Idempotency-Key": "   "},
            json={"application_input": "Notion"},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")

    def test_invalid_explicit_scheme_is_422_before_repository(self):
        with patch(
            "oauth_investigation_api.api1_router.Api1Repository",
        ) as repository:
            response = self.client.post(
                "/api/v1/investigations",
                headers={"Idempotency-Key": "request-004"},
                json={"application_input": "http://example.com"},
            )
        self.assertEqual(response.status_code, 422)
        repository.assert_not_called()

    def test_database_connection_failure_returns_sanitized_503(self):
        class FailingRepository:
            def create_investigation(self, *args, **kwargs):
                raise psycopg.OperationalError("private-host and secret DSN")

        with patch(
            "oauth_investigation_api.api1_router.Api1Repository",
            return_value=FailingRepository(),
        ):
            response = self.client.post(
                "/api/v1/investigations",
                headers={"Idempotency-Key": "request-005"},
                json={"application_input": "Notion"},
            )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "service_unavailable")
        self.assertTrue(response.json()["error"]["retryable"])
        self.assertIsNone(response.json()["error"]["details"])
        self.assertNotIn("private-host", response.text)
        self.assertNotIn("secret DSN", response.text)


if __name__ == "__main__":
    unittest.main()
