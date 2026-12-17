"""Disposable PostgreSQL persistence tests for Documentation Discovery."""
from __future__ import annotations

import asyncio
import json
import os
import unittest
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from oauth_investigation_api.worker.documentation_discovery import DocumentationDiscoveryStage
from oauth_investigation_api.worker.lease import WorkerLeaseRepository
from oauth_investigation_api.worker.safe_http import WorkerFetchError, WorkerFetchResult

CI_WORKER_PASSWORD = "oauth-worker-discovery-ci-only"
ROOT = "https://developers.stage2.test/docs"
ROOT_HTML = b"""<!doctype html><html><head><title>Example Developer Documentation</title></head>
<body><h1>Developer documentation</h1>
<a href="/oauth/setup">OAuth setup</a>
<a href="/apps/register">Register an application</a>
<a href="/settings/permissions">Configure scopes and permissions</a>
<a href="/policies/review">App review and verification</a>
</body></html>"""
PAGES = {
    "https://developers.stage2.test/oauth/setup": b"<html><head><title>OAuth Setup</title></head><body>OAuth authorization and token exchange</body></html>",
    "https://developers.stage2.test/apps/register": b"<html><head><title>Register an App</title></head><body>Register your application</body></html>",
    "https://developers.stage2.test/settings/permissions": b"<html><head><title>Configure Permissions</title></head><body>Configure scopes and permissions</body></html>",
    "https://developers.stage2.test/policies/review": b"<html><head><title>App Review and Verification</title></head><body>Approval and verification policy</body></html>",
}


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


def worker_dsn():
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


class FakeFetcher:
    def __init__(self):
        self.urls: list[str] = []
        self.budgets = []

    async def __call__(self, url, *, budget, allowed_redirect_hosts=None):
        self.urls.append(url)
        self.budgets.append(budget)
        if url != ROOT and url not in PAGES:
            # Like the real fetcher: a host with nothing to serve fails cleanly
            # (the stage may probe sibling docs hosts such as docs.<domain>).
            raise WorkerFetchError("dns_no_addresses")
        body = ROOT_HTML if url == ROOT else PAGES[url]
        return WorkerFetchResult(
            requested_url=url,
            final_url=url,
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=body,
            redirects_followed=0,
        )


class DocumentationDiscoveryPostgresTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        required = ("PGHOST", "PGDATABASE", "PGUSER", "PGPASSWORD")
        if not all(os.environ.get(name) for name in required):
            raise unittest.SkipTest("Disposable PostgreSQL CI environment is not configured.")
        cls.worker_database_url = worker_dsn()

    def create_run(self, domain="stage2.test", developer_url=ROOT):
        investigation_id, run_id, application_id = uuid4(), uuid4(), uuid4()
        trace_id, event_id = uuid4(), uuid4()
        identity_evidence = [
            {
                "evidence_id": "official-site",
                "evidence_type": "official_website",
                "source_url": f"https://{domain}/",
                "source_title": "Example official website",
                "source_authority": "official",
                "verification_status": "verified",
                "supports": "canonical_domain",
                "observed_value": domain,
                "relationship": "official_product_domain",
                "retrieved_at": "2026-12-07T10:00:00Z",
                "content_hash": None,
                "notes": "Synthetic verified identity fixture.",
            },
            {
                "evidence_id": "official-developer-docs",
                "evidence_type": "official_developer_documentation",
                "source_url": developer_url,
                "source_title": "Example official developer documentation",
                "source_authority": "official",
                "verification_status": "verified",
                "supports": "canonical_domain",
                "observed_value": domain,
                "relationship": "officially_linked_developer_documentation",
                "retrieved_at": "2026-12-07T10:00:00Z",
                "content_hash": None,
                "notes": "Synthetic developer documentation linked from the official website.",
            },
        ]
        with admin_connection() as connection:
            connection.execute(
                """
                INSERT INTO private.oauth_applications
                    (id,canonical_name,normalized_name,identity_key,canonical_domain,
                     website_url,developer_url,aliases,metadata)
                VALUES (%s,'Example Stage Two','example stage two',%s,%s,%s,%s,
                        '[]'::jsonb,%s::jsonb)
                """,
                (
                    application_id,
                    f"domain:v1:{domain}",
                    domain,
                    f"https://{domain}/",
                    developer_url,
                    json.dumps({
                        "identity_policy_version": "domain.v1",
                        "identity_evidence": identity_evidence,
                    }),
                ),
            )
            connection.execute(
                """
                INSERT INTO private.oauth_investigations
                    (id,application_id,submitted_input,scenario_input)
                VALUES (%s,%s,'Example Stage Two','{}'::jsonb)
                """,
                (investigation_id, application_id),
            )
            connection.execute(
                """
                INSERT INTO private.oauth_investigation_runs
                    (id,investigation_id,run_number,execution_mode,status,available_at)
                VALUES (%s,%s,1,'initial','queued','1900-01-01T00:00:00Z'::timestamptz)
                """,
                (run_id, investigation_id),
            )
            connection.execute(
                """
                INSERT INTO private.oauth_investigation_events
                    (event_id,run_id,sequence_number,event_version,event_type,event_timestamp,
                     trace_id,producer,payload,artifact_refs,error,metadata,idempotency_key)
                VALUES (%s,%s,1,'1.0','investigation.created',clock_timestamp(),%s,
                        %s::jsonb,'{}'::jsonb,'[]'::jsonb,NULL,%s::jsonb,%s)
                """,
                (
                    event_id,
                    run_id,
                    trace_id,
                    json.dumps({
                        "producer_type": "deterministic_service",
                        "producer_name": "ci_fixture",
                        "producer_version": "1.0",
                    }),
                    json.dumps({"idempotency_key": f"fixture-created:{run_id}"}),
                    f"fixture-created:{run_id}",
                ),
            )
            connection.execute(
                "UPDATE private.oauth_investigation_runs SET last_event_sequence=1 WHERE id=%s",
                (run_id,),
            )
            first = connection.execute(
                """
                SELECT id FROM private.oauth_investigation_runs
                WHERE (status='queued' AND available_at<=clock_timestamp())
                   OR (status='running' AND lease_expires_at<=clock_timestamp())
                   OR (status='needs_review' AND available_at<=clock_timestamp()
                       AND metadata->>'review_resume_mode' IN
                           ('evaluate_response','continue_with_limitation','await_new_review'))
                ORDER BY available_at,created_at FOR UPDATE SKIP LOCKED LIMIT 1
                """
            ).fetchone()
            if first is None or first[0] != run_id:
                raise AssertionError("Synthetic fixture is not first in the disposable queue.")
        return investigation_id, run_id

    async def test_persists_discovered_sources_stage_output_and_events(self):
        investigation_id, run_id = self.create_run()
        worker_id = f"ci-doc-discovery-{uuid4().hex[:12]}"
        repository = WorkerLeaseRepository(
            self.worker_database_url, worker_id, lease_duration_seconds=3600
        )
        lease = repository.claim_next()
        self.assertIsNotNone(lease)
        self.assertEqual(lease.run_id, run_id)

        fetcher = FakeFetcher()
        stage = DocumentationDiscoveryStage(repository, fetcher=fetcher)
        result = await stage.execute(lease)

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.source_count, 5)
        self.assertEqual(len(set(id(item) for item in fetcher.budgets)), 1)

        with admin_connection() as connection:
            stage_row = connection.execute(
                """
                SELECT input_json,output_json FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='documentation_discovery'
                """,
                (run_id,),
            ).fetchone()
            sources = connection.execute(
                """
                SELECT id,source_url,source_authority,retrieval_status,content_hash,content_excerpt,metadata
                FROM private.oauth_guide_sources
                WHERE investigation_id=%s AND run_id=%s ORDER BY source_url
                """,
                (investigation_id, run_id),
            ).fetchall()
            events = connection.execute(
                """
                SELECT event_type,payload FROM private.oauth_investigation_events
                WHERE run_id=%s ORDER BY sequence_number
                """,
                (run_id,),
            ).fetchall()

        self.assertEqual(stage_row[0]["contract_version"], "documentation_discovery.input.v1")
        output = stage_row[1]
        self.assertEqual(output["contract_version"], "documentation_discovery.output.v1")
        self.assertEqual(output["discovery_status"], "completed")
        self.assertEqual(len(output["sources"]), 5)
        self.assertEqual(output["coverage"]["oauth_setup"], "found")
        self.assertEqual(output["coverage"]["application_registration"], "found")
        self.assertEqual(output["coverage"]["provider_configuration"], "found")
        self.assertEqual(output["coverage"]["approval_and_verification"], "found")
        self.assertEqual(len(sources), 5)
        self.assertTrue(all(row[2] == "official" for row in sources))
        self.assertTrue(all(row[3] == "retrieved" for row in sources))
        self.assertTrue(all(row[4] for row in sources))
        self.assertTrue(all(row[5] for row in sources))
        self.assertTrue(all(row[6]["document_category"] for row in sources))
        persisted_ids = {str(row[0]) for row in sources}
        output_ids = {item["source_id"] for item in output["sources"]}
        self.assertEqual(output_ids, persisted_ids)
        event_types = [row[0] for row in events]
        self.assertEqual(event_types.count("source.discovered"), 5)
        self.assertEqual(event_types.count("source.retrieved"), 5)
        discovered_keys = {
            row[1]["source_key"] for row in events if row[0] == "source.discovered"
        }
        self.assertEqual(discovered_keys, persisted_ids)
        self.assertIn("stage.started", event_types)
        self.assertIn("stage.completed", event_types)


    async def test_partially_retrieved_source_uses_its_own_event_type(self):
        investigation_id, run_id = self.create_run(
            domain="stage2-partial.test",
            developer_url="https://developers.stage2-partial.test/docs",
        )
        worker_id = f"ci-doc-partial-{uuid4().hex[:12]}"
        repository = WorkerLeaseRepository(
            self.worker_database_url, worker_id, lease_duration_seconds=3600
        )
        lease = repository.claim_next()
        self.assertIsNotNone(lease)
        self.assertEqual(lease.run_id, run_id)

        class PartiallyReadableFetcher:
            async def __call__(self, url, *, budget, allowed_redirect_hosts=None):
                return WorkerFetchResult(
                    requested_url=url,
                    final_url=url,
                    status_code=200,
                    headers={"content-type": "text/plain"},
                    body=b"not an HTML document",
                    redirects_followed=0,
                )

        result = await DocumentationDiscoveryStage(
            repository, fetcher=PartiallyReadableFetcher()
        ).execute(lease)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.discovery_status, "partial")

        with admin_connection() as connection:
            stage_row = connection.execute(
                """
                SELECT status,output_json FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='documentation_discovery'
                """,
                (run_id,),
            ).fetchone()
            event_types = [
                row[0] for row in connection.execute(
                    "SELECT event_type FROM private.oauth_investigation_events WHERE run_id=%s",
                    (run_id,),
                ).fetchall()
            ]

        self.assertEqual(stage_row[0], "completed")
        self.assertEqual(stage_row[1]["discovery_status"], "partial")
        self.assertIn("source.partially_retrieved", event_types)
        self.assertNotIn("source.retrieved", event_types)



if __name__ == "__main__":
    unittest.main()
