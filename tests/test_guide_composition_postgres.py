"""PostgreSQL 17 integration test for Stage 7 lease-fenced draft persistence."""
from __future__ import annotations

import os
import json
import unittest
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo

import test_test_planning_postgres as planning_fixture
from oauth_investigation_api.worker.guide_composition import OUTPUT_CONTRACT, persist_stage7_draft
from oauth_investigation_api.worker.guide_composition_stage import GuideCompositionStage
from oauth_investigation_api.worker.lease import WorkerLeaseRepository
from test_guide_composition import snapshot as sample_snapshot
from test_guide_composition_models import SCHEMA_PATH, example_from_schema


def valid_guide(run_id):
    guide = example_from_schema(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))
    guide["metadata"]["investigation_run_id"] = str(run_id)
    return guide


class GuideCompositionPostgresTests(unittest.TestCase):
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

    def test_stage7_draft_and_terminal_lifecycle_are_persisted_atomically(self):
        fixture = planning_fixture.TestPlanningPostgresTests()
        _investigation_id, run_id, _application_id = fixture.create_run()
        # Make this fixture the oldest eligible row so claim_next cannot take a
        # queued run left by another integration test.
        with self.admin_connection() as connection:
            connection.execute(
                "UPDATE private.oauth_investigation_runs SET available_at='1800-01-01T00:00:00Z' WHERE id=%s",
                (run_id,),
            )
        repository = WorkerLeaseRepository(
            self.worker_database_url,
            f"ci-test-guide-composition-{uuid4().hex[:10]}",
            lease_duration_seconds=3600,
        )
        lease = repository.claim_next()
        self.assertIsNotNone(lease)
        self.assertEqual(lease.run_id, run_id)

        async def unused_composer(_context, _schema):
            raise AssertionError("Persistence-only integration test must not call the model.")

        stage = GuideCompositionStage(repository, composer=unused_composer)
        stage_snapshot = sample_snapshot().model_copy(update={
            "run_id": lease.run_id,
            "investigation_id": lease.investigation_id,
        })
        attempt = stage._begin_stage(lease, stage_snapshot)
        guide = valid_guide(lease.run_id)
        output = {
            "contract_version": OUTPUT_CONTRACT,
            "composition_status": "completed",
            "generation": {
                "provider": "integration_test",
                "model": "deterministic_fixture",
                "structured_output": "composer_only_schema",
                "schema_version": "oauth-guide-1.0",
            },
            "guide_json": guide,
        }
        persist_stage7_draft(
            repository,
            lease,
            stage_run_id=attempt["stage_run_id"],
            trace_id=attempt["trace_id"],
            started_event_id=attempt["started_event_id"],
            attempt_number=attempt["attempt_number"],
            started_at=attempt["started_at"],
            output=output,
        )

        with self.admin_connection() as connection:
            stage_row = connection.execute(
                """
                SELECT status,started_at,completed_at,output_json,error
                FROM private.oauth_investigation_stage_runs
                WHERE id=%s AND run_id=%s
                """,
                (attempt["stage_run_id"], run_id),
            ).fetchone()
            events = connection.execute(
                """
                SELECT event_type,parent_event_id,stage_run_id
                FROM private.oauth_investigation_events
                WHERE stage_run_id=%s
                ORDER BY sequence_number
                """,
                (attempt["stage_run_id"],),
            ).fetchall()

        self.assertEqual(stage_row[0], "completed")
        self.assertIsNotNone(stage_row[1])
        self.assertIsNotNone(stage_row[2])
        self.assertEqual(
            stage_row[3]["guide_json"]["metadata"]["investigation_run_id"],
            str(run_id),
        )
        self.assertEqual(stage_row[3]["contract_version"], OUTPUT_CONTRACT)
        self.assertIsNone(stage_row[4])
        self.assertEqual([row[0] for row in events], ["stage.started", "stage.completed"])
        self.assertIsNone(events[0][1])
        self.assertEqual(events[1][1], attempt["started_event_id"])
        self.assertEqual(events[0][2], attempt["stage_run_id"])
        self.assertEqual(events[1][2], attempt["stage_run_id"])


if __name__ == "__main__":
    unittest.main()
