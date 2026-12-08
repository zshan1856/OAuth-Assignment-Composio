"""PostgreSQL 17 integration tests for Stage 9 atomic guide publication."""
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
from oauth_investigation_api.worker.guide_publication_stage import GuidePublicationStage
from oauth_investigation_api.worker.guide_validation_stage import GuideValidationStage
from oauth_investigation_api.worker.lease import WorkerLeaseRepository
from test_guide_composition import draft, snapshot_for_run


class GuidePublicationPostgresTests(unittest.TestCase):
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

    def _prepare_validated_guide(self):
        fixture = planning_fixture.TestPlanningPostgresTests()
        investigation_id, run_id, application_id = fixture.create_run()
        with self.admin_connection() as connection:
            connection.execute(
                "UPDATE private.oauth_investigation_runs SET available_at='1800-01-01T00:00:00Z' WHERE id=%s",
                (run_id,),
            )
        repository = WorkerLeaseRepository(
            self.worker_database_url,
            f"ci-test-guide-publication-{uuid4().hex[:10]}",
            lease_duration_seconds=3600,
        )
        lease = repository.claim_next()
        self.assertIsNotNone(lease)
        self.assertEqual(lease.run_id, run_id)
        with self.admin_connection() as connection:
            persisted_application_id = connection.execute(
                "SELECT application_id FROM private.oauth_investigations WHERE id=%s",
                (investigation_id,),
            ).fetchone()[0]
        self.assertEqual(application_id, persisted_application_id)
        snapshot = snapshot_for_run(lease.run_id, lease.investigation_id)
        reconciled_stages = []
        for upstream in snapshot.stages:
            output = dict(upstream.output_json)
            if upstream.stage_name == "application_resolution":
                output["application_id"] = str(persisted_application_id)
            elif upstream.stage_name in {"documentation_discovery", "managed_oauth_lookup"}:
                output["application"] = {
                    **output["application"],
                    "application_id": str(persisted_application_id),
                }
            elif upstream.stage_name == "evidence_extraction":
                output["application"] = {
                    **output["application"],
                    "application_id": str(persisted_application_id),
                }
            reconciled_stages.append(upstream.model_copy(update={"output_json": output}))
        snapshot = snapshot.model_copy(update={
            "application": snapshot.application.model_copy(update={"application_id": persisted_application_id}),
            "stages": reconciled_stages,
        })

        async def composer(_context, _schema):
            return draft()

        stage7_output = asyncio.run(compose_guide(snapshot, composer))
        self.assertEqual(stage7_output["guide_json"]["application"]["id"], str(persisted_application_id))
        stage7 = GuideCompositionStage(repository, composer=composer)
        stage7_attempt = stage7._begin_stage(lease, snapshot)
        persist_stage7_draft(
            repository, lease,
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
            validation = asyncio.run(GuideValidationStage(repository).execute(lease))
        self.assertEqual(validation.status, "completed")
        self.assertEqual(validation.detail["validation_status"], "valid")
        return investigation_id, run_id, repository, lease, stage7_attempt

    def test_stage9_publishes_json_atomically_and_reuses_on_retry(self):
        investigation_id, run_id, repository, lease, _stage7_attempt = self._prepare_validated_guide()
        stage = GuidePublicationStage(repository)
        first = asyncio.run(stage.execute(lease))
        self.assertEqual(first.status, "completed", first.reason)
        self.assertEqual(first.detail["publication_status"], "published")
        self.assertEqual(first.detail["version_number"], 1)
        self.assertIsInstance(first.detail["guide_json"], dict)
        self.assertEqual(first.detail["guide_json"]["metadata"]["guide_version"], 1)

        second = asyncio.run(stage.execute(lease))
        self.assertEqual(second.status, "completed")
        self.assertEqual(second.detail["guide_version_id"], first.detail["guide_version_id"])
        self.assertEqual(second.reason, "already_published")

        with self.admin_connection() as connection:
            guide_rows = connection.execute(
                """
                SELECT version_number,source_run_id,guide_json,content_hash
                FROM private.oauth_guide_versions WHERE investigation_id=%s
                ORDER BY version_number
                """,
                (investigation_id,),
            ).fetchall()
            stage_row = connection.execute(
                """
                SELECT status,output_json,error FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='guide_publication'
                """,
                (run_id,),
            ).fetchone()
            events = connection.execute(
                """
                SELECT event_type,event_id,parent_event_id,stage_run_id,artifact_refs
                FROM private.oauth_investigation_events
                WHERE stage_run_id=(
                    SELECT id FROM private.oauth_investigation_stage_runs
                    WHERE run_id=%s AND stage_name='guide_publication'
                )
                ORDER BY sequence_number
                """,
                (run_id,),
            ).fetchall()

        self.assertEqual(len(guide_rows), 1)
        self.assertEqual(guide_rows[0][0], 1)
        self.assertEqual(guide_rows[0][1], run_id)
        self.assertEqual(guide_rows[0][2], first.detail["guide_json"])
        self.assertEqual(guide_rows[0][3], first.detail["content_hash"])
        self.assertEqual(stage_row[0], "completed")
        self.assertEqual(stage_row[1]["guide_version_id"], first.detail["guide_version_id"])
        self.assertIsNone(stage_row[2])
        self.assertEqual([row[0] for row in events], ["stage.started", "stage.completed"])
        self.assertEqual(events[1][2], events[0][1])
        self.assertEqual(events[0][3], events[1][3])
        self.assertEqual(events[1][4][0]["artifact_type"], "oauth_guide_version")

    def test_stage9_refuses_non_valid_stage8_without_inserting_version(self):
        investigation_id, run_id, repository, lease, _stage7_attempt = self._prepare_validated_guide()
        with self.admin_connection() as connection:
            connection.execute(
                """
                UPDATE private.oauth_investigation_stage_runs
                SET status='blocked',
                    output_json=jsonb_set(output_json,'{validation_status}','"needs_review"'::jsonb)
                WHERE run_id=%s AND stage_name='guide_validation'
                """,
                (run_id,),
            )
        result = asyncio.run(GuidePublicationStage(repository).execute(lease))
        self.assertEqual(result.status, "blocked")
        with self.admin_connection() as connection:
            count = connection.execute(
                "SELECT count(*) FROM private.oauth_guide_versions WHERE investigation_id=%s",
                (investigation_id,),
            ).fetchone()[0]
        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
