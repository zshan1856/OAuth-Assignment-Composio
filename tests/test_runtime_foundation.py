"""Runtime Foundation contract tests; all database interactions are mocked."""

import asyncio
import os
import unittest
from datetime import datetime, timezone
from importlib.metadata import version
from unittest.mock import patch

import psycopg

from fastapi.testclient import TestClient

from oauth_investigation_api.app import create_app
from oauth_investigation_api.database import check_database_connection
from oauth_investigation_api.worker.config import (
    WorkerConfigurationError,
    WorkerSettings,
)
from oauth_investigation_api.worker.lifecycle import run_worker_lifecycle


class RuntimeFoundationTests(unittest.TestCase):
    def test_health_is_public_and_returns_exact_contract(self):
        with patch.dict(
            os.environ,
            {"DATABASE_URL": "postgresql://api-role:secret@example.invalid/db", "API_VERSION": "9.9.9"},
            clear=True,
        ):
            with patch(
                "oauth_investigation_api.health.check_database_connection",
                return_value=True,
            ) as probe:
                with TestClient(create_app()) as client:
                    response = client.get("/api/v1/health")
                    second_response = client.get("/api/v1/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(response.json()),
            {"status", "service", "version", "timestamp"},
        )
        self.assertEqual(response.json()["status"], "healthy")
        self.assertEqual(response.json()["service"], "oauth-investigation-api")
        self.assertEqual(response.json()["version"], version("oauth-investigation-api"))
        self.assertNotEqual(response.json()["version"], "9.9.9")
        timestamp = datetime.fromisoformat(response.json()["timestamp"].replace("Z", "+00:00"))
        self.assertEqual(timestamp.tzinfo, timezone.utc)
        second_timestamp = datetime.fromisoformat(
            second_response.json()["timestamp"].replace("Z", "+00:00")
        )
        self.assertGreaterEqual(second_timestamp, timestamp)
        self.assertEqual(probe.call_count, 2)

    def test_missing_api_database_configuration_returns_safe_503(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch("oauth_investigation_api.health.check_database_connection") as probe:
                with TestClient(create_app()) as client:
                    response = client.get("/api/v1/health")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(probe.call_count, 0)
        payload = response.json()["error"]
        self.assertEqual(
            set(payload),
            {"code", "message", "details", "retryable", "request_id"},
        )
        self.assertEqual(payload["code"], "service_unavailable")
        self.assertEqual(payload["details"], None)
        self.assertTrue(payload["retryable"])
        self.assertTrue(payload["request_id"])

    def test_database_failure_returns_safe_503_without_driver_details_in_body_or_logs(self):
        secret_dsn = "postgresql://user:top-secret@private-host/private-db"
        secret_error = "secret connection details must not escape"
        with patch.dict(os.environ, {"DATABASE_URL": secret_dsn}, clear=True):
            with patch(
                "oauth_investigation_api.health.check_database_connection",
                side_effect=psycopg.OperationalError(secret_error),
            ):
                with self.assertLogs("oauth_investigation_api", level="INFO") as captured:
                    with TestClient(create_app()) as client:
                        response = client.get("/api/v1/health")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "service_unavailable")
        self.assertNotIn(secret_error, response.text)
        self.assertNotIn("postgresql://", response.text)
        log_output = "\\n".join(captured.output)
        self.assertNotIn(secret_error, log_output)
        self.assertNotIn(secret_dsn, log_output)
        self.assertNotIn("private-host", log_output)

    def test_health_rejects_query_parameters_with_shared_422_envelope(self):
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://api"}, clear=True):
            with patch(
                "oauth_investigation_api.health.check_database_connection",
                return_value=True,
            ) as probe:
                with TestClient(create_app()) as client:
                    response = client.get("/api/v1/health?verbose=true")

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")
        self.assertEqual(
            set(response.json()["error"]),
            {"code", "message", "details", "retryable", "request_id"},
        )
        self.assertIsNone(response.json()["error"]["details"])
        self.assertFalse(response.json()["error"]["retryable"])
        self.assertTrue(response.json()["error"]["request_id"])
        probe.assert_not_called()

    def test_health_rejects_request_body_before_database_probe(self):
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://api"}, clear=True):
            with patch(
                "oauth_investigation_api.health.check_database_connection",
                return_value=True,
            ) as probe:
                with TestClient(create_app()) as client:
                    response = client.request(
                        "GET",
                        "/api/v1/health",
                        content=b'{"unexpected":true}',
                    )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")
        self.assertEqual(
            set(response.json()["error"]),
            {"code", "message", "details", "retryable", "request_id"},
        )
        self.assertTrue(response.json()["error"]["request_id"])
        probe.assert_not_called()

    def test_package_metadata_failure_prevents_startup(self):
        with patch("oauth_investigation_api.app.installed_package_version", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                with TestClient(create_app()):
                    pass

    def test_invalid_package_version_metadata_prevents_startup(self):
        with patch("oauth_investigation_api.app.version", return_value="not-a-valid-version"):
            with self.assertRaisesRegex(RuntimeError, "metadata is invalid"):
                with TestClient(create_app()):
                    pass

    def test_cors_allows_only_exact_origins_and_approved_preflight(self):
        approved_origins = (
            "https://oauth-agent-production.weweb.io",
            "https://oauth-agent-editor.weweb.io",
        )
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://api"}, clear=True):
            with patch("oauth_investigation_api.health.check_database_connection", return_value=True):
                with TestClient(create_app()) as client:
                    allowed = [
                        client.options(
                            "/api/v1/health",
                            headers={
                                "Origin": origin,
                                "Access-Control-Request-Method": "POST",
                                "Access-Control-Request-Headers": "content-type,idempotency-key",
                            },
                        )
                        for origin in approved_origins
                    ]
                    denied_origin = client.options(
                        "/api/v1/health",
                        headers={
                            "Origin": "https://unapproved.example",
                            "Access-Control-Request-Method": "GET",
                        },
                    )
                    denied_method = client.options(
                        "/api/v1/health",
                        headers={
                            "Origin": approved_origins[0],
                            "Access-Control-Request-Method": "PUT",
                        },
                    )
                    denied_header = client.options(
                        "/api/v1/health",
                        headers={
                            "Origin": approved_origins[0],
                            "Access-Control-Request-Method": "POST",
                            "Access-Control-Request-Headers": "authorization",
                        },
                    )

        for origin, response in zip(approved_origins, allowed):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers.get("access-control-allow-origin"), origin)
            self.assertIn("GET", response.headers.get("access-control-allow-methods", ""))
            self.assertIn("POST", response.headers.get("access-control-allow-methods", ""))
            self.assertIn("OPTIONS", response.headers.get("access-control-allow-methods", ""))
            allowed_headers = response.headers.get("access-control-allow-headers", "").lower()
            self.assertIn("content-type", allowed_headers)
            self.assertIn("idempotency-key", allowed_headers)
            self.assertNotIn("authorization", allowed_headers)
            self.assertNotIn("access-control-allow-credentials", response.headers)

        self.assertNotIn("access-control-allow-origin", denied_origin.headers)
        self.assertEqual(denied_method.status_code, 400)
        self.assertEqual(denied_header.status_code, 400)

    def test_unexpected_error_is_sanitized_and_non_retryable(self):
        app = create_app()

        @app.get("/test-unexpected-error")
        async def unexpected_error():
            raise RuntimeError("sensitive internal exception text")

        with patch.dict(os.environ, {}, clear=True):
            with self.assertLogs("oauth_investigation_api", level="INFO") as captured:
                with TestClient(app, raise_server_exceptions=False) as client:
                    response = client.get("/test-unexpected-error")

        self.assertEqual(response.status_code, 500)
        payload = response.json()["error"]
        self.assertEqual(
            set(payload),
            {"code", "message", "details", "retryable", "request_id"},
        )
        self.assertEqual(payload["code"], "internal_error")
        self.assertIsNone(payload["details"])
        self.assertFalse(payload["retryable"])
        self.assertNotIn("sensitive internal exception text", response.text)
        self.assertNotIn("sensitive internal exception text", "\\n".join(captured.output))

    def test_worker_database_credential_does_not_fall_back_to_api_credential(self):
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://api-only"}, clear=True):
            with self.assertRaises(WorkerConfigurationError):
                WorkerSettings.from_environment()

        with patch.dict(
            os.environ,
            {"WORKER_DATABASE_URL": "postgresql://worker-only", "WORKER_ID": "ci-worker-config-test"},
            clear=True,
        ):
            self.assertEqual(
                WorkerSettings.from_environment().database_url,
                "postgresql://worker-only",
            )

    def test_worker_lifecycle_cancels_loop_on_shutdown(self):
        async def exercise():
            shutdown = asyncio.Event()
            started = asyncio.Event()
            cancelled = asyncio.Event()

            async def fake_loop(stop_event):
                started.set()
                try:
                    await stop_event.wait()
                    await asyncio.Future()
                except asyncio.CancelledError:
                    cancelled.set()
                    raise

            task = asyncio.create_task(run_worker_lifecycle(fake_loop, shutdown))
            await started.wait()
            shutdown.set()
            await task
            self.assertTrue(cancelled.is_set())

        asyncio.run(exercise())

    def test_worker_lifecycle_propagates_shutdown_cleanup_failure(self):
        async def exercise():
            shutdown = asyncio.Event()
            started = asyncio.Event()

            async def failing_cleanup_loop(stop_event):
                started.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    raise RuntimeError("worker cleanup failed")

            task = asyncio.create_task(run_worker_lifecycle(failing_cleanup_loop, shutdown))
            await started.wait()
            shutdown.set()
            with self.assertRaisesRegex(RuntimeError, "worker cleanup failed"):
                await task

        asyncio.run(exercise())

    def test_worker_lifecycle_fails_closed_without_loop(self):
        async def exercise():
            with self.assertRaises(RuntimeError):
                await run_worker_lifecycle(None, asyncio.Event())

        asyncio.run(exercise())

    def test_database_probe_is_bounded_and_checks_authenticated_role(self):
        class FakeCursor:
            def fetchone(self):
                return ("oauth_api",)

        class FakeConnection:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def execute(self, sql):
                calls["sql"] = sql
                return FakeCursor()

        calls = {}

        def fake_connect(dsn, **kwargs):
            calls["dsn"] = dsn
            calls["kwargs"] = kwargs
            return FakeConnection()

        self.assertTrue(
            check_database_connection(
                "postgresql://api",
                connect_timeout_seconds=3,
                statement_timeout_ms=2000,
                connect=fake_connect,
            )
        )
        self.assertEqual(calls["sql"], "SELECT session_user")
        self.assertEqual(calls["kwargs"]["connect_timeout"], 3)
        self.assertEqual(calls["kwargs"]["options"], "-c statement_timeout=2000")
        self.assertTrue(calls["kwargs"]["autocommit"])

    def test_database_probe_rejects_non_oauth_api_login(self):
        class FakeCursor:
            def fetchone(self):
                return ("postgres",)

        class FakeConnection:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def execute(self, sql):
                return FakeCursor()

        self.assertFalse(
            check_database_connection(
                "postgresql://wrong-role",
                connect=lambda *args, **kwargs: FakeConnection(),
            )
        )


if __name__ == "__main__":
    unittest.main()
