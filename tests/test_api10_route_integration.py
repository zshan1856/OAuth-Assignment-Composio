"""API 10 route contract, status mapping and strict request tests."""

import os
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient

from oauth_investigation_api.app import create_app
from oauth_investigation_api.api10_repository import (
    InvestigationNotFoundError, RunNotResumableError, ActiveRunExistsError,
    IdempotencyConflictError, Api10ForbiddenError, Api10UnavailableError,
)

INVESTIGATION_ID = "2e4aaf63-74df-4ad2-ae8a-1d40d4e3d101"
RUN_ID = "5e4aaf63-74df-4ad2-ae8a-1d40d4e3d104"


def accepted(mode="resume"):
    return {
        "investigation_id": INVESTIGATION_ID,
        "run_id": RUN_ID,
        "run_number": 1 if mode == "resume" else 2,
        "execution_mode": mode,
        "status": "queued",
        "created_at": "2026-12-08T00:00:00.000000Z",
    }


class FakeApi10Repository:
    calls = []
    error = None

    def __init__(self, database_url, **kwargs):
        self.database_url = database_url

    def create_run(self, investigation_id, execution_mode, idempotency_key):
        type(self).calls.append((str(investigation_id), execution_mode, idempotency_key))
        if type(self).error:
            raise type(self).error
        return accepted(execution_mode)


class Api10RouteIntegrationTests(unittest.TestCase):
    def setUp(self):
        FakeApi10Repository.calls = []
        FakeApi10Repository.error = None
        env = patch.dict(os.environ, {"DATABASE_URL": "postgresql://oauth_api:test@localhost/test"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        client = TestClient(create_app())
        self.client = client.__enter__()
        self.client.headers.update({"Authorization": "Bearer " + "A" * 43})
        self.addCleanup(client.__exit__, None, None, None)

    def _fake(self):
        return patch("oauth_investigation_api.api10_router.Api10Repository", FakeApi10Repository)

    def _post(self, body=None, key="api10-test"):
        return self.client.post(
            f"/api/v1/investigations/{INVESTIGATION_ID}/runs",
            json=body or {"execution_mode": "resume"},
            headers={"Idempotency-Key": key},
        )

    def test_resume_and_retry_return_202_exact_six_field_snapshot(self):
        for mode in ("resume", "retry"):
            with self.subTest(mode=mode), self._fake():
                response = self._post({"execution_mode": mode}, f"api10-{mode}")
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json(), accepted(mode))
            self.assertEqual(set(response.json()), {
                "investigation_id", "run_id", "run_number", "execution_mode", "status", "created_at"
            })

    def test_missing_blank_and_oversized_idempotency_key_are_rejected(self):
        with self._fake():
            missing = self.client.post(
                f"/api/v1/investigations/{INVESTIGATION_ID}/runs",
                json={"execution_mode": "resume"},
            )
            blank = self._post(key="  ")
            oversized = self._post(key="x" * 256)
        self.assertEqual([missing.status_code, blank.status_code, oversized.status_code], [422, 422, 422])
        self.assertEqual(FakeApi10Repository.calls, [])

    def test_unknown_fields_and_invalid_mode_are_rejected(self):
        bodies = [
            {"execution_mode": "resume", "force": True},
            {"execution_mode": "continue"},
            {"execution_mode": "retry", "investigation_id": INVESTIGATION_ID},
        ]
        with self._fake():
            responses = [self._post(body) for body in bodies]
        self.assertTrue(all(r.status_code == 422 for r in responses))
        self.assertEqual(FakeApi10Repository.calls, [])

    def test_invalid_investigation_uuid_is_rejected(self):
        with self._fake():
            response = self.client.post(
                "/api/v1/investigations/not-a-uuid/runs",
                json={"execution_mode": "resume"},
                headers={"Idempotency-Key": "api10-bad-id"},
            )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(FakeApi10Repository.calls, [])

    def test_error_mapping(self):
        cases = [
            (InvestigationNotFoundError, 404, "investigation_not_found"),
            (RunNotResumableError, 409, "run_not_resumable"),
            (ActiveRunExistsError, 409, "active_run_exists"),
            (IdempotencyConflictError, 409, "idempotency_conflict"),
            (Api10ForbiddenError, 403, "forbidden"),
            (Api10UnavailableError, 503, "service_unavailable"),
        ]
        for error_type, status, code in cases:
            with self.subTest(error=error_type.__name__):
                FakeApi10Repository.error = error_type()
                with self._fake():
                    response = self._post()
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json()["error"]["code"], code)


if __name__ == "__main__":
    unittest.main()
