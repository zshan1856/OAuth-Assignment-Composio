"""Disposable PostgreSQL persistence test for Stage 6 Browser Execution."""
from __future__ import annotations

import json
import os
import unittest
from datetime import datetime, timezone
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo

from oauth_investigation_api.worker.browser_execution import (
    BrowserExecutionStage,
    BrowserTestResult,
)
from oauth_investigation_api.worker.lease import WorkerLeaseRepository
from oauth_investigation_api.worker.test_planning import TestPlanningStage
from test_test_planning_postgres import TestPlanningPostgresTests


class FakeBrowserExecutor:
    def __init__(self, *, fetcher):
        self.fetcher = fetcher

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def execute_test(self, item, *, allowed_hosts, budget):
        return BrowserTestResult(
            status="completed",
            execution_result={
                "contract_version": "browser_test_result.v1",
                "outcome": "quotes_visible",
                "source_results": [{
                    "source_id": item["plan"]["source_refs"][0]["source_id"],
                    "quote_visible": True,
                    "http_status": 200,
                }],
                "assertion_count": 1,
                "passed_assertion_count": 1,
                "failed_assertion_count": 0,
            },
            assertions=[{
                "assertion": "cited_quote_visible_in_public_documentation",
                "status": "passed",
            }],
            artifacts=[{
                "artifact_type": "visible_text_evidence",
                "quote": item["plan"]["source_refs"][0]["quote"],
            }],
            browser_metadata={
                "engine": "chromium",
                "network_transport": "dns_pinned_safe_https_fetcher",
                "cookies_persisted": False,
            },
        )


class BrowserExecutionPostgresTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        required = ("PGHOST", "PGDATABASE", "PGUSER", "PGPASSWORD")
        if not all(os.environ.get(name) for name in required):
            raise unittest.SkipTest("Disposable PostgreSQL CI environment is not configured.")
        TestPlanningPostgresTests.setUpClass()
        cls.worker_database_url = TestPlanningPostgresTests.worker_database_url

    @staticmethod
    def admin_connection():
        return psycopg.connect(make_conninfo(
            host=os.environ["PGHOST"],
            port=os.environ.get("PGPORT", "5432"),
            dbname=os.environ["PGDATABASE"],
            user=os.environ["PGUSER"],
            password=os.environ["PGPASSWORD"],
        ))

    async def test_persists_browser_results_and_leaves_human_plans_planned(self):
        fixture = TestPlanningPostgresTests()
        investigation_id, run_id, _ = fixture.create_run()
        repository = WorkerLeaseRepository(
            self.worker_database_url,
            f"ci-test-browser-execution-{uuid4().hex[:10]}",
            lease_duration_seconds=3600,
        )
        lease = repository.claim_next()
        self.assertIsNotNone(lease)
        self.assertEqual(lease.run_id, run_id)

        planned = await TestPlanningStage(repository).execute(lease)
        self.assertGreater(planned.planned_test_count, 0)

        result = await BrowserExecutionStage(
            repository,
            executor_factory=FakeBrowserExecutor,
        ).execute(lease)

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.executed_test_count, 1)
        self.assertEqual(result.passed_test_count, 1)
        self.assertGreater(result.pending_human_test_count, 0)

        with self.admin_connection() as connection:
            stage = connection.execute(
                """
                SELECT status,input_json,output_json
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='browser_execution'
                """,
                (run_id,),
            ).fetchone()
            tests = connection.execute(
                """
                SELECT status,test_type,execution_result,assertions,artifacts,browser_metadata
                FROM private.oauth_test_runs
                WHERE investigation_id=%s AND run_id=%s
                ORDER BY created_at,id
                """,
                (investigation_id, run_id),
            ).fetchall()
            event_types = [
                row[0] for row in connection.execute(
                    "SELECT event_type FROM private.oauth_investigation_events WHERE run_id=%s",
                    (run_id,),
                ).fetchall()
            ]

        self.assertEqual(stage[0], "completed")
        self.assertEqual(stage[1]["contract_version"], "browser_execution.input.v1")
        self.assertEqual(stage[2]["contract_version"], "browser_execution.output.v1")
        self.assertEqual(stage[2]["summary"]["executed_test_count"], 1)
        self.assertEqual(sum(1 for row in tests if row[0] == "completed"), 1)
        self.assertTrue(any(row[0] == "planned" for row in tests))
        completed = next(row for row in tests if row[0] == "completed")
        self.assertEqual(completed[2]["outcome"], "quotes_visible")
        self.assertTrue(completed[3])
        self.assertTrue(completed[4])
        self.assertTrue(completed[5])
        self.assertIn("test.started", event_types)
        self.assertIn("test.completed", event_types)
        self.assertIn("stage.started", event_types)
        self.assertIn("stage.completed", event_types)


if __name__ == "__main__":
    unittest.main()
