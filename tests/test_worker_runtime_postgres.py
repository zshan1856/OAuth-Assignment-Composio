"""Disposable-PostgreSQL integration tests for the lease-fenced worker runtime.

These tests run only when the CI PostgreSQL environment is present. They create
synthetic investigations in that disposable database, authenticate directly as
oauth_worker, and never touch shared Supabase or production queues.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
import unittest
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from oauth_investigation_api.worker.consumer import WorkerQueueConsumer
from oauth_investigation_api.worker.lease import (
    WorkerLease,
    WorkerLeaseProtocolError,
    WorkerLeaseRepository,
)
from oauth_investigation_api.worker.lifecycle import run_worker_lifecycle
from oauth_investigation_api.worker.supervisor import LeaseSupervisor


CI_WORKER_PASSWORD = "oauth-worker-disposable-ci-only"


def admin_connection():
    return psycopg.connect(
        make_conninfo(
            host=os.environ["PGHOST"],
            port=os.environ.get("PGPORT", "5432"),
            dbname=os.environ["PGDATABASE"],
            user=os.environ["PGUSER"],
            password=os.environ["PGPASSWORD"],
        )
    )


def provision_worker_dsn() -> str:
    # Migration 003 intentionally creates oauth_worker without a password.
    # Provision a test-only password in the disposable CI database, then connect
    # as oauth_worker directly (the production worker never SET ROLE/escalates).
    with admin_connection() as connection:
        connection.execute(
            sql.SQL("ALTER ROLE oauth_worker PASSWORD {}").format(
                sql.Literal(CI_WORKER_PASSWORD)
            )
        )
    return make_conninfo(
        host=os.environ["PGHOST"],
        port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ["PGDATABASE"],
        user="oauth_worker",
        password=CI_WORKER_PASSWORD,
    )


class SyntheticRuntimeOperation:
    """Prove claim, lease-fenced write and event publication without a fake stage."""

    def __init__(self, repository: WorkerLeaseRepository, worker_id: str):
        self.repository = repository
        self.worker_id = worker_id

    def execute(self, lease: WorkerLease) -> None:
        with self.repository.fenced_transaction(lease) as connection:
            run = connection.execute(
                """
                SELECT investigation_id, metadata
                FROM private.oauth_investigation_runs
                WHERE id = %s
                FOR UPDATE
                """,
                (lease.run_id,),
            ).fetchone()
            if run is None or run[1].get("worker_runtime_smoke_test") is not True:
                raise RuntimeError("Refusing to execute a non-synthetic worker test run.")

            # This no-op update is intentional: it proves the database permits a
            # protected write only while this exact lease is current, without
            # changing a domain value or creating a stage-run record.
            protected_write = connection.execute(
                """
                UPDATE private.oauth_investigation_runs
                SET updated_at = updated_at
                WHERE id = %s
                RETURNING id
                """,
                (lease.run_id,),
            ).fetchone()
            if protected_write is None:
                raise RuntimeError("Current worker lease did not authorize the protected write.")

            event = {
                "event_id": str(uuid4()),
                "event_version": "1.0",
                "event_type": "investigation.completed",
                "event_timestamp": datetime.now(timezone.utc).isoformat(),
                "run_id": str(lease.run_id),
                "trace_id": str(uuid4()),
                "stage_run_id": None,
                "parent_event_id": None,
                "sequence_number": 1,
                "producer": {
                    "producer_type": "deterministic_service",
                    "producer_name": "worker_runtime_smoke_test",
                    "producer_version": "1.0",
                },
                "payload": {},
                "artifact_refs": [],
                "error": None,
                "metadata": {
                    "idempotency_key": (
                        f"worker-runtime-smoke:{lease.run_id}:{lease.lease_generation}"
                    )
                },
            }
            appended = connection.execute(
                """
                SELECT event_id, sequence_number, replayed
                FROM private.oauth_append_event(%s::jsonb, %s, %s, %s)
                """,
                (
                    json.dumps(event),
                    self.worker_id,
                    lease.lease_generation,
                    lease.lease_capability,
                ),
            ).fetchone()
            if appended is None or appended[2] is not False:
                raise RuntimeError("Synthetic worker completion event was not newly persisted.")


class WorkerRuntimePostgresTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        required = ("PGHOST", "PGDATABASE", "PGUSER", "PGPASSWORD")
        if not all(os.environ.get(name) for name in required):
            raise unittest.SkipTest("Disposable PostgreSQL CI environment is not configured.")
        cls.worker_dsn = provision_worker_dsn()

    def create_synthetic_run(self) -> tuple[str, str]:
        investigation_id = uuid4()
        with admin_connection() as connection:
            connection.execute(
                """
                INSERT INTO private.oauth_investigations
                    (id, submitted_input, scenario_input)
                VALUES (%s, %s, %s::jsonb)
                """,
                (
                    investigation_id,
                    "CI-only worker runtime smoke test",
                    json.dumps({"worker_runtime_smoke_test": True}),
                ),
            )
            run_id = uuid4()
            connection.execute(
                """
                INSERT INTO private.oauth_investigation_runs
                    (id, investigation_id, run_number, execution_mode, status,
                     available_at, metadata)
                VALUES (%s, %s, 1, 'initial', 'queued',
                        '1900-01-01T00:00:00Z'::timestamptz, %s::jsonb)
                """,
                (
                    run_id,
                    investigation_id,
                    json.dumps({"worker_runtime_smoke_test": True}),
                ),
            )
            first_eligible = connection.execute(
                """
                SELECT id
                FROM private.oauth_investigation_runs
                WHERE (status='queued' AND available_at<=clock_timestamp())
                   OR (status='running' AND lease_expires_at<=clock_timestamp())
                   OR (status='needs_review' AND available_at<=clock_timestamp()
                       AND metadata->>'review_resume_mode' IN
                           ('evaluate_response','continue_with_limitation','await_new_review'))
                ORDER BY available_at, created_at
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """
            ).fetchone()
            if first_eligible is None or first_eligible[0] != run_id:
                raise AssertionError(
                    "Synthetic fixture is not first in the disposable queue; refusing to claim another run."
                )
        return str(investigation_id), str(run_id)

    async def test_worker_claims_executes_and_completes_synthetic_operation(self):
        _investigation_id, run_id = self.create_synthetic_run()
        worker_id = f"ci-runtime-{uuid4().hex[:16]}"
        repository = WorkerLeaseRepository(
            self.worker_dsn,
            worker_id,
            lease_duration_seconds=30,
        )
        shutdown = asyncio.Event()
        operation = SyntheticRuntimeOperation(repository, worker_id)

        async def handler(lease):
            await asyncio.to_thread(operation.execute, lease)
            shutdown.set()

        consumer = WorkerQueueConsumer(
            repository,
            LeaseSupervisor(repository, renewal_interval_seconds=5),
            handler,
            poll_interval_seconds=0.1,
        )
        await run_worker_lifecycle(consumer.run, shutdown)

        with admin_connection() as connection:
            run = connection.execute(
                """
                SELECT status, worker_id, lease_expires_at, heartbeat_at,
                       metadata->>'lease_capability_sha256'
                FROM private.oauth_investigation_runs
                WHERE id=%s
                """,
                (run_id,),
            ).fetchone()
            events = connection.execute(
                """
                SELECT event_type, sequence_number
                FROM private.oauth_investigation_events
                WHERE run_id=%s
                ORDER BY sequence_number
                """,
                (run_id,),
            ).fetchall()
            stage_count = connection.execute(
                "SELECT count(*) FROM private.oauth_investigation_stage_runs WHERE run_id=%s",
                (run_id,),
            ).fetchone()[0]

        self.assertEqual(run[0], "completed")
        self.assertIsNone(run[1])
        self.assertIsNone(run[2])
        self.assertIsNone(run[3])
        self.assertIsNone(run[4])
        self.assertEqual(events, [("investigation.completed", 1)])
        self.assertEqual(stage_count, 0)

    async def test_stale_worker_cannot_perform_fenced_run_write_after_reclaim(self):
        _investigation_id, run_id = self.create_synthetic_run()
        old_worker_id = f"ci-stale-{uuid4().hex[:16]}"
        new_worker_id = f"ci-current-{uuid4().hex[:16]}"
        old_repository = WorkerLeaseRepository(
            self.worker_dsn, old_worker_id, lease_duration_seconds=30
        )
        new_repository = WorkerLeaseRepository(
            self.worker_dsn, new_worker_id, lease_duration_seconds=30
        )

        old_lease = await asyncio.to_thread(old_repository.claim_next)
        self.assertIsNotNone(old_lease)
        self.assertEqual(str(old_lease.run_id), run_id)

        with admin_connection() as connection:
            connection.execute(
                """
                UPDATE private.oauth_investigation_runs
                SET lease_expires_at=clock_timestamp()-interval '1 second'
                WHERE id=%s
                """,
                (run_id,),
            )

        new_lease = await asyncio.to_thread(new_repository.claim_next)
        self.assertIsNotNone(new_lease)
        self.assertEqual(str(new_lease.run_id), run_id)
        self.assertGreater(new_lease.lease_generation, old_lease.lease_generation)

        # The repository rejects an expired/reassigned lease before yielding a
        # transaction. This is stronger than allowing a no-op transaction and
        # relying only on row-level security to reject the later write.
        with self.assertRaises(WorkerLeaseProtocolError):
            with old_repository.fenced_transaction(old_lease) as connection:
                connection.execute(
                    """
                    UPDATE private.oauth_investigation_runs
                    SET updated_at = updated_at
                    WHERE id = %s
                    RETURNING id
                    """,
                    (old_lease.run_id,),
                ).fetchone()

        SyntheticRuntimeOperation(new_repository, new_worker_id).execute(new_lease)


if __name__ == "__main__":
    unittest.main()
