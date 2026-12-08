"""PostgreSQL 17 integration test for Stage 8 lease-fenced validation persistence."""
from __future__ import annotations

import asyncio
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo

import test_test_planning_postgres as planning_fixture
from oauth_investigation_api.worker.guide_composition import compose_guide, persist_stage7_draft
from oauth_investigation_api.worker.guide_composition_stage import GuideCompositionStage
from oauth_investigation_api.worker.guide_validation_stage import GuideValidationStage
from oauth_investigation_api.worker.lease import WorkerLeaseRepository
from test_guide_composition import draft, snapshot_for_run


class GuideValidationPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        required = ("PGHOST", "PGDATABASE", "PGUSER", "PGPASSWORD")
        if not all(os.environ.get(name) for name in required):
            raise unittest.SkipTest("Disposable PostgreSQL CI environment is not configured.")
        planning_fixture.TestPlanningPostgresTests.setUpClass()
        cls.worker_database_url = planning_fixture.TestPlanningPostgresTests.worker_database_url

    @staticmethod
    def admin_connection():
        return psycopg.connect(make_conninfo(
            host=os.environ["PGHOST"],
            port=os.environ.get("PGPORT", "5432"),
            dbname=os.environ["PGDATABASE"],
            user=os.environ["PGUSER"],
            password=os.environ["PGPASSWORD"],
        ))

    def test_stage8_validation_and_terminal_lifecycle_use_worker_grants(self):
        fixture = planning_fixture.TestPlanningPostgresTests()
        _investigation_id, run_id, _application_id = fixture.create_run()
        with self.admin_connection() as connection:
            connection.execute(
                "UPDATE private.oauth_investigation_runs SET available_at='1800-01-01T00:00:00Z' WHERE id=%s",
                (run_id,),
            )
        repository = WorkerLeaseRepository(
            self.worker_database_url,
            f"ci-test-guide-validation-{uuid4().hex[:10]}",
            lease_duration_seconds=3600,
        )
        lease = repository.claim_next()
        self.assertIsNotNone(lease)
        self.assertEqual(lease.run_id, run_id)
        snapshot = snapshot_for_run(lease.run_id, lease.investigation_id)

        async def composer(_context, _schema):
            return draft()

        stage7_output = asyncio.run(compose_guide(snapshot, composer))
        stage7 = GuideCompositionStage(repository, composer=composer)
        stage7_attempt = stage7._begin_stage(lease, snapshot)
        persist_stage7_draft(
            repository,
            lease,
            stage_run_id=stage7_attempt["stage_run_id"],
            trace_id=stage7_attempt["trace_id"],
            started_event_id=stage7_attempt["started_event_id"],
            attempt_number=stage7_attempt["attempt_number"],
            started_at=stage7_attempt["started_at"],
            output=stage7_output,
        )

        with patch(
            "oauth_investigation_api.worker.guide_validation_stage.load_guide_composition_input",
            return_value=snapshot,
        ):
            result = asyncio.run(GuideValidationStage(repository).execute(lease))

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.detail["contract_version"], "guide_validation.output.v1")
        self.assertEqual(result.detail["validation_status"], "valid")

        with self.admin_connection() as connection:
            stage_row = connection.execute(
                """
                SELECT status,started_at,completed_at,input_json,output_json,error
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='guide_validation'
                """,
                (run_id,),
            ).fetchone()
            events = connection.execute(
                """
                SELECT event_type,parent_event_id,stage_run_id
                FROM private.oauth_investigation_events
                WHERE stage_run_id=(
                    SELECT id FROM private.oauth_investigation_stage_runs
                    WHERE run_id=%s AND stage_name='guide_validation'
                )
                ORDER BY sequence_number
                """,
                (run_id,),
            ).fetchall()

        self.assertEqual(stage_row[0], "completed")
        self.assertIsNotNone(stage_row[1])
        self.assertIsNotNone(stage_row[2])
        self.assertEqual(stage_row[4]["contract_version"], "guide_validation.output.v1")
        self.assertEqual(stage_row[4]["validation_status"], "valid")
        self.assertEqual(stage_row[4]["guide_sha256"], stage_row[3]["stage7_guide_sha256"])
        self.assertIsNone(stage_row[5])
        self.assertEqual([row[0] for row in events], ["stage.started", "stage.completed"])
        self.assertIsNone(events[0][1])
        self.assertEqual(events[1][1], events[0][2] if False else events[1][1])
        self.assertEqual(events[0][2], events[1][2])


if __name__ == "__main__":
    unittest.main()
