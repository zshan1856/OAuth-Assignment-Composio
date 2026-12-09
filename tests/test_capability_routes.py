import logging
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from oauth_investigation_api.app import create_app, logger


INVESTIGATION = "d4f5e0d2-79bb-4c4b-8a66-18e8c2f5b10a"
RUN = "e5f6e1e3-89cc-4d5c-9b77-29f9d3a6c21b"
REVIEW = "f607f2f4-9add-4e6d-ac88-3a0ae4b7d32c"
GUIDE = "a607f2f4-9add-4e6d-ac88-3a0ae4b7d32d"


class CapabilityRouteTests(unittest.TestCase):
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
        self.addCleanup(self.context.__exit__, None, None, None)

    def test_apis_1_to_10_reject_missing_capability(self):
        requests = [
            ("post", "/api/v1/investigations", {"headers": {"Idempotency-Key": "x"}, "json": {"application_input": "Notion"}}),
            ("get", "/api/v1/investigations", {}),
            ("get", f"/api/v1/investigations/{INVESTIGATION}", {}),
            ("get", f"/api/v1/investigations/{INVESTIGATION}/runs/latest", {}),
            ("get", f"/api/v1/runs/{RUN}/events", {}),
            ("get", f"/api/v1/investigations/{INVESTIGATION}/guide", {}),
            ("get", f"/api/v1/investigations/{INVESTIGATION}/guide-versions", {}),
            ("get", f"/api/v1/guide-versions/{GUIDE}", {}),
            ("post", f"/api/v1/investigations/{INVESTIGATION}/reviews/{REVIEW}/response", {"headers": {"Idempotency-Key": "x"}, "json": {"action": "dismiss", "response": None}}),
            ("post", f"/api/v1/investigations/{INVESTIGATION}/runs", {"headers": {"Idempotency-Key": "x"}, "json": {"execution_mode": "resume"}}),
        ]
        for method, path, kwargs in requests:
            with self.subTest(method=method, path=path):
                response = getattr(self.client, method)(path, **kwargs)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["error"]["code"], "unauthorized")
                self.assertEqual(set(response.json()["error"]), {
                    "code", "message", "details", "retryable", "request_id",
                })

    def test_invalid_capability_precedes_body_validation(self):
        requests = [
            ("post", "/api/v1/investigations", {
                "headers": {"Idempotency-Key": "x"},
                "json": {"unexpected": "field"},
            }),
            ("post", f"/api/v1/investigations/{INVESTIGATION}/reviews/{REVIEW}/response", {
                "headers": {"Idempotency-Key": "x"},
                "json": {"unexpected": "field"},
            }),
            ("post", f"/api/v1/investigations/{INVESTIGATION}/runs", {
                "headers": {"Idempotency-Key": "x"},
                "json": {"execution_mode": "invalid"},
            }),
        ]
        invalid_tokens = (
            None,
            "Bearer malformed",
            "Basic " + ("A" * 43),
        )
        for method, path, kwargs in requests:
            for authorization in invalid_tokens:
                with self.subTest(method=method, path=path, authorization=authorization):
                    headers = dict(kwargs["headers"])
                    if authorization is not None:
                        headers["Authorization"] = authorization
                    response = getattr(self.client, method)(
                        path, headers=headers, json=kwargs["json"]
                    )
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.json()["error"]["code"], "unauthorized")

    def test_cors_preflight_remains_public(self):
        response = self.client.options(
            f"/api/v1/investigations/{INVESTIGATION}/runs",
            headers={
                "Origin": "https://oauth-agent-production.weweb.io",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type,idempotency-key",
            },
        )
        self.assertNotEqual(response.status_code, 401)
        self.assertEqual(
            response.headers.get("access-control-allow-origin"),
            "https://oauth-agent-production.weweb.io",
        )

    def test_bearer_credentials_are_redacted_across_process_loggers(self):
        secret = "A" * 43
        cases = (
            (logger, "request header Authorization: Bearer %s"),
            (logging.getLogger("uvicorn.access"), "Authorization: Bearer %s"),
            (logging.getLogger("uvicorn.error"), "request failed for Bearer %s"),
            (logging.getLogger("third_party.telemetry"), "captured header bearer %s"),
        )
        for target_logger, message in cases:
            with self.subTest(logger=target_logger.name):
                with self.assertLogs(target_logger, level="WARNING") as captured:
                    target_logger.warning(message, secret)
                rendered = "\\n".join(captured.output)
                self.assertNotIn(secret, rendered)
                self.assertIn("[REDACTED]", rendered)

    def test_health_remains_public(self):
        # This test verifies the route is not capability-protected. Keep the
        # readiness probe mocked so it cannot attempt authentication against
        # the disposable PostgreSQL service using the placeholder test DSN.
        with patch(
            "oauth_investigation_api.health.check_database_connection",
            return_value=False,
        ) as probe:
            response = self.client.get("/api/v1/health")

        self.assertEqual(response.status_code, 503)
        self.assertNotEqual(response.status_code, 401)
        probe.assert_called_once()


if __name__ == "__main__":
    unittest.main()
