"""API 10 repository behavior against disposable PostgreSQL 17."""

import os
import unittest
from datetime import datetime, timezone
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from oauth_investigation_api.api1_models import InvestigationCreateRequest
from oauth_investigation_api.api1_repository import Api1Repository
from oauth_investigation_api.api10_repository import (
    Api10Repository,
    ActiveRunExistsError,
    IdempotencyConflictError,
    RunNotResumableError,
)


@unittest.skipUnless(os.environ.get("PGHOST"), "Disposable PostgreSQL CI service is not configured")
class Api10RepositoryPostgresTests(unittest.TestCase):
    def setUp(self):
        self.database_url = (
            f"postgresql://{os.environ.get('PGUSER', 'postgres')}:"
            f"{os.environ.get('PGPASSWORD', 'postgres')}@"
            f"{os.environ.get('PGHOST', 'localhost')}:"
            f"{os.environ.get('PGPORT', '5432')}/"
            f"{os.environ.get('PGDATABASE', 'oauth_validation')}"
        )

    def _connect_api(self, *args, **kwargs):
        connection = psycopg.connect(*args, **kwargs)
        connection.execute("SET SESSION AUTHORIZATION oauth_api")
        return connection

    def _create_run(self, status="failed", *, retryable=True, pending_review=False, leased=False):
        created = Api1Repository(
            self.database_url, connect=self._connect_api
        ).create_investigation(
            InvestigationCreateRequest(
                application_input=f"Synthetic API 10 fixture {uuid4()}",
            ),
            f"ci-api10-create-{uuid4()}",
            package_version="0.1.0",
        )
        investigation_id = UUID(created["investigation_id"])
        run_id = UUID(created["run_id"])
        last_error = (
            {"error_code": "PROVIDER_UNAVAILABLE", "retryable": retryable}
            if status == "failed" else None
        )
        try:
            with psycopg.connect(self.database_url) as connection:
                connection.execute(
                    """
                    UPDATE private.oauth_investigation_runs
                    SET status=%s, last_error=%s::jsonb,
                        completed_at=CASE WHEN %s IN ('failed','partial','completed')
                                          THEN clock_timestamp() ELSE NULL END,
                        worker_id=%s,
                        lease_expires_at=CASE WHEN %s THEN clock_timestamp()+interval '2 minutes' ELSE NULL END,
                        heartbeat_at=CASE WHEN %s THEN clock_timestamp() ELSE NULL END,
                        updated_at=clock_timestamp(),
                        metadata=CASE WHEN %s
                          THEN jsonb_set(metadata,'{review_state}',%s::jsonb,true)
                          ELSE metadata END
                    WHERE id=%s
                    """,
                    (
                        status,
                        None if last_error is None else Jsonb(last_error),
                        status,
                        "fixture-worker" if leased else None,
                        leased,
                        leased,
                        pending_review,
                        Jsonb({"reviews": [{
                            "review_id": str(uuid4()),
                            "status": "pending",
                            "review_type": "configuration_choice",
                        }]}) if pending_review else Jsonb({}),
                        run_id,
                    ),
                )
        except Exception:
            self._cleanup(investigation_id, run_id)
            raise
        return investigation_id, run_id

    def _cleanup(self, investigation_id, run_id):
        with psycopg.connect(self.database_url) as connection:
            connection.execute(
                "DELETE FROM private.oauth_investigation_events WHERE run_id=%s",
                (run_id,),
            )
            connection.execute(
                "DELETE FROM private.oauth_investigation_stage_runs WHERE run_id=%s",
                (run_id,),
            )
            connection.execute(
                "DELETE FROM private.oauth_investigation_runs WHERE id=%s",
                (run_id,),
            )
            connection.execute(
                "DELETE FROM private.oauth_investigations WHERE id=%s",
                (investigation_id,),
            )

    def _repository(self):
        return Api10Repository(self.database_url, connect=self._connect_api)

    def test_resume_preserves_run_and_exact_idempotent_snapshot(self):
        investigation_id, run_id = self._create_run()
        try:
            repository = self._repository()
            accepted = repository.create_run(investigation_id, "resume", "api10-resume-replay")
            self.assertEqual(set(accepted), {
                "investigation_id", "run_id", "run_number",
                "execution_mode", "status", "created_at",
            })
            self.assertEqual(accepted["investigation_id"], str(investigation_id))
            self.assertEqual(accepted["run_id"], str(run_id))
            self.assertEqual(accepted["run_number"], 1)
            self.assertEqual(accepted["execution_mode"], "resume")
            self.assertEqual(accepted["status"], "queued")

            with psycopg.connect(self.database_url) as connection:
                row = connection.execute(
                    """
                    SELECT id, run_number, execution_mode, status,
                           jsonb_array_length(resume_requests), resume_requests->0
                    FROM private.oauth_investigation_runs WHERE id=%s
                    """, (run_id,)
                ).fetchone()
                self.assertEqual(row[:5], (run_id, 1, "resume", "queued", 1))
                self.assertEqual(row[5]["response_json"], accepted)
                # Prove replay uses the persisted snapshot even after later state changes.
                connection.execute(
                    "UPDATE private.oauth_investigation_runs SET status='completed',completed_at=clock_timestamp() WHERE id=%s",
                    (run_id,),
                )

            replay = repository.create_run(investigation_id, "resume", "api10-resume-replay")
            self.assertEqual(replay, accepted)
            with self.assertRaises(IdempotencyConflictError):
                repository.create_run(investigation_id, "retry", "api10-resume-replay")
        finally:
            self._cleanup(investigation_id, run_id)

    def test_retry_creates_new_run_and_persists_matching_snapshot(self):
        investigation_id, original_run_id = self._create_run(status="partial")
        try:
            accepted = self._repository().create_run(
                investigation_id, "retry", "api10-retry-idempotency"
            )
            self.assertEqual(accepted["execution_mode"], "retry")
            self.assertEqual(accepted["run_number"], 2)
            self.assertEqual(accepted["status"], "queued")
            self.assertNotEqual(accepted["run_id"], str(original_run_id))

            with psycopg.connect(self.database_url) as connection:
                row = connection.execute(
                    """
                    SELECT id, run_number, execution_mode, status, created_at,
                           idempotency_key, request_hash, response_json
                    FROM private.oauth_investigation_runs
                    WHERE id=%s
                    """, (UUID(accepted["run_id"]),)
                ).fetchone()
                self.assertEqual(row[0], UUID(accepted["run_id"]))
                self.assertEqual(row[1:4], (2, "retry", "queued"))
                self.assertEqual(row[5], "api10-retry-idempotency")
                self.assertEqual(row[7], accepted)
                response_created = datetime.fromisoformat(
                    accepted["created_at"].replace("Z", "+00:00")
                )
                self.assertEqual(row[4], response_created)

            self.assertEqual(
                self._repository().create_run(
                    investigation_id, "retry", "api10-retry-idempotency"
                ),
                accepted,
            )
        finally:
            # Remove retry row before its parent investigation.
            with psycopg.connect(self.database_url) as connection:
                connection.execute(
                    "DELETE FROM private.oauth_investigation_runs WHERE investigation_id=%s AND run_number=2",
                    (investigation_id,),
                )
            self._cleanup(investigation_id, original_run_id)

    def test_permanent_failure_and_pending_review_are_not_resumable(self):
        for kwargs in ({"retryable": False}, {"pending_review": True}):
            investigation_id, run_id = self._create_run(**kwargs)
            try:
                with self.assertRaises(RunNotResumableError):
                    self._repository().create_run(
                        investigation_id, "resume", f"api10-rejected-{uuid4()}"
                    )
            finally:
                self._cleanup(investigation_id, run_id)

    def test_active_run_blocks_retry_and_resume(self):
        investigation_id, run_id = self._create_run(status="queued")
        try:
            for mode in ("resume", "retry"):
                with self.subTest(mode=mode), self.assertRaises(ActiveRunExistsError):
                    self._repository().create_run(
                        investigation_id, mode, f"api10-active-{mode}-{uuid4()}"
                    )
        finally:
            self._cleanup(investigation_id, run_id)

    def test_rls_filtered_resume_update_never_returns_false_acceptance(self):
        investigation_id, run_id = self._create_run(leased=True)
        try:
            with self.assertRaises(RunNotResumableError):
                self._repository().create_run(
                    investigation_id, "resume", "api10-lease-filtered"
                )
            with psycopg.connect(self.database_url) as connection:
                row = connection.execute(
                    "SELECT status, jsonb_array_length(resume_requests) FROM private.oauth_investigation_runs WHERE id=%s",
                    (run_id,),
                ).fetchone()
                self.assertEqual(row, ("failed", 0))
        finally:
            self._cleanup(investigation_id, run_id)


if __name__ == "__main__":
    unittest.main()
