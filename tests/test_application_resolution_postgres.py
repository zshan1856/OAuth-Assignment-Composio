"""Disposable PostgreSQL tests for the Application Resolution stage.

All rows are synthetic and all worker connections authenticate directly as
oauth_worker against the ephemeral PostgreSQL service used by CI.
"""
from __future__ import annotations

import asyncio
import json
import os
import unittest
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from oauth_investigation_api.worker.application_resolution import (
    VerifiedApplicationIdentity,
    _sanitize_fetch_observation,
)
from oauth_investigation_api.worker.lease import WorkerLeaseRepository
from oauth_investigation_api.worker.safe_http import WorkerFetchResult
from oauth_investigation_api.worker.config import WorkerSettings
from oauth_investigation_api.worker.main import build_production_consumer
from oauth_investigation_api.worker.managed_oauth_lookup import ComposioManagedOAuthClient
from test_guide_composition import draft
from test_browser_execution_postgres import FakeBrowserExecutor
from oauth_investigation_api.worker.orchestrator import (
    STAGE_ORDER,
    StageExecutionResult,
    build_investigation_orchestrator,
)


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


def official_evidence(domain="example.com"):
    return [{
        "evidence_id": "official-site-1",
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
        "notes": "Synthetic CI fixture representing independently verified official evidence.",
    }]


def completed_later_stage_handlers():
    """Test-only placeholders for Stages 7–8; Stage 9 rejects missing persisted validation output."""
    handlers = {}
    for stage_name in STAGE_ORDER[6:8]:
        async def completed(_lease, _stage_name=stage_name):
            return StageExecutionResult(status="completed", detail=_stage_name)
        handlers[stage_name] = completed
    return handlers


class FakeDocumentationFetcher:
    """Synthetic docs response used by orchestrator integration tests."""

    async def __call__(self, url, *, budget, allowed_redirect_hosts):
        return WorkerFetchResult(
            requested_url=url,
            final_url=url,
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=(
                b"<html><head><title>Example Developer Documentation</title></head>"
                b'<body>OAuth developer setup documentation. <a href="/oauth/setup">OAuth setup</a></body></html>'
            ),
            redirects_followed=0,
        )


def official_developer_evidence(domain="example.com"):
    docs_host = f"docs.{domain}"
    return {
        "evidence_id": "official-developer-docs-1",
        "evidence_type": "official_developer_documentation",
        "source_url": f"https://{docs_host}/",
        "source_title": "Example official developer documentation",
        "source_authority": "official",
        "verification_status": "verified",
        "supports": "canonical_domain",
        "observed_value": domain,
        "relationship": "officially_linked_developer_documentation",
        "retrieved_at": "2026-12-07T10:00:00Z",
        "content_hash": None,
        "notes": "Synthetic official developer documentation fixture.",
    }


class FakeEvidenceExtractor:
    """No-network Stage 4 fixture for tests focused on identity and discovery."""

    api_key = "synthetic-ci-key"
    fetcher = None
    model = "synthetic-evidence-extractor"

    async def extract(self, _application, _sources):
        return {
            "claims": [],
            "limitations": ["Synthetic fixture intentionally returns no evidence claims."],
        }


class ApplicationResolutionPostgresTests(unittest.IsolatedAsyncioTestCase):
    def test_fetch_observation_persistence_removes_full_urls_and_query_data(self):
        sanitized = _sanitize_fetch_observation({
            "requested_url": "https://user:secret@example.com/oauth/start?client_secret=hidden#fragment",
            "final_url": "https://login.example.net/callback?code=private",
            "final_host": "login.example.net",
            "http_status": 200,
            "content_type": "text/html; charset=utf-8",
            "reachable": True,
            "verification_status": "not_verified",
        })
        self.assertEqual(sanitized["requested_host"], "example.com")
        self.assertEqual(sanitized["final_host"], "login.example.net")
        self.assertEqual(sanitized["http_status"], 200)
        self.assertTrue(sanitized["reachable"])
        serialized = json.dumps(sanitized)
        for sensitive in ("secret", "/oauth", "callback", "fragment", "private"):
            self.assertNotIn(sensitive, serialized)

    @classmethod
    def setUpClass(cls):
        required = ("PGHOST", "PGDATABASE", "PGUSER", "PGPASSWORD")
        if not all(os.environ.get(name) for name in required):
            raise unittest.SkipTest("Disposable PostgreSQL CI environment is not configured.")
        cls.worker_database_url = worker_dsn()

    def create_run(self, submitted_input="Example App", candidate=None, submitted_url=None):
        investigation_id = uuid4()
        run_id = uuid4()
        trace_id = uuid4()
        event_id = uuid4()
        with admin_connection() as connection:
            connection.execute(
                """
                INSERT INTO private.oauth_investigations
                    (id, submitted_input, submitted_url, scenario_input)
                VALUES (%s, %s, %s, '{}'::jsonb)
                """,
                (investigation_id, submitted_input, submitted_url),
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
                        %s::jsonb,'{}'::jsonb,'[]'::jsonb,NULL,
                        %s::jsonb,%s)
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
            if candidate:
                connection.execute(
                    """
                    INSERT INTO private.oauth_applications
                        (id,canonical_name,normalized_name,identity_key,canonical_domain,
                         website_url,developer_url,aliases,metadata)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,'[]'::jsonb,%s::jsonb)
                    """,
                    (
                        candidate["id"],
                        candidate["canonical_name"],
                        candidate["normalized_name"],
                        candidate["identity_key"],
                        candidate["canonical_domain"],
                        candidate["website_url"],
                        candidate.get("developer_url"),
                        json.dumps(candidate["metadata"]),
                    ),
                )

            first_eligible = connection.execute(
                """
                SELECT id FROM private.oauth_investigation_runs
                WHERE (status='queued' AND available_at<=clock_timestamp())
                   OR (status='running' AND lease_expires_at<=clock_timestamp())
                   OR (status='needs_review' AND available_at<=clock_timestamp()
                       AND metadata->>'review_resume_mode' IN
                           ('evaluate_response','continue_with_limitation','await_new_review'))
                ORDER BY available_at,created_at
                FOR UPDATE SKIP LOCKED LIMIT 1
                """
            ).fetchone()
            if first_eligible is None or first_eligible[0] != run_id:
                raise AssertionError(
                    "Synthetic fixture is not first in the disposable queue; refusing to claim another run."
                )
        return investigation_id, run_id

    def claim(self, run_id):
        worker_id = f"ci-app-resolution-{uuid4().hex[:12]}"
        repository = WorkerLeaseRepository(
            self.worker_database_url,
            worker_id,
            lease_duration_seconds=3600,
        )
        lease = repository.claim_next()
        self.assertIsNotNone(lease)
        self.assertEqual(str(lease.run_id), str(run_id))
        return repository, lease

    async def test_reuses_only_existing_record_with_verified_identity_evidence(self):
        app_id = uuid4()
        candidate = {
            "id": app_id,
            "canonical_name": "Example App",
            "normalized_name": "example app",
            "identity_key": "domain:v1:example.com",
            "canonical_domain": "example.com",
            "website_url": "https://example.com/",
            "developer_url": "https://docs.example.com/",
            "metadata": {
                "identity_policy_version": "domain.v1",
                "identity_evidence": official_evidence() + [official_developer_evidence()],
                "application_variants": [],
            },
        }
        investigation_id, run_id = self.create_run(candidate=candidate)
        repository, lease = self.claim(run_id)
        orchestrator = build_investigation_orchestrator(
            repository,
            later_stage_handlers=completed_later_stage_handlers(),
            fetcher=FakeDocumentationFetcher(),
            evidence_client=FakeEvidenceExtractor(),
        )

        result = await orchestrator.run(lease)
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.completed_stages, STAGE_ORDER[:8])
        self.assertEqual(result.halted_stage, "guide_publication")
        self.assertEqual(
            result.stage_result.detail.reason,
            "publication_upstream_stage_missing",
        )

        with admin_connection() as connection:
            linked = connection.execute(
                "SELECT application_id FROM private.oauth_investigations WHERE id=%s",
                (investigation_id,),
            ).fetchone()[0]
            stage_row = connection.execute(
                """
                SELECT status,input_json,output_json
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='application_resolution'
                """,
                (run_id,),
            ).fetchone()
            events = connection.execute(
                """
                SELECT event_id,event_type,stage_run_id,parent_event_id
                FROM private.oauth_investigation_events
                WHERE run_id=%s ORDER BY sequence_number
                """,
                (run_id,),
            ).fetchall()

        self.assertEqual(linked, app_id)
        self.assertEqual(stage_row[0], "completed")
        self.assertEqual(stage_row[1]["contract_version"], "application_resolution.input.v1")
        self.assertEqual(stage_row[2]["contract_version"], "application_resolution.output.v1")
        self.assertEqual(stage_row[2]["identity_key"], "domain:v1:example.com")
        self.assertEqual(
            [row[1] for row in events],
            [
                "investigation.created",
                "investigation.started",
                "stage.started",
                "stage.completed",
                "stage.started",
                "source.discovered",
                "source.retrieved",
                "source.discovered",
                "source.retrieved",
                "stage.completed",
                "stage.started",
                "stage.completed",
                "stage.started",
                "stage.completed",
                "stage.started",
                "stage.completed",
                "stage.started",
                "stage.completed",
                "investigation.partial",
            ],
        )
        stage_two_started = next(
            row for row in events if row[1] == "stage.started" and row[2] != events[2][2]
        )
        stage_two_completed = next(
            row for row in events if row[1] == "stage.completed" and row[2] == stage_two_started[2]
        )
        self.assertEqual(stage_two_completed[3], stage_two_started[0])

    async def test_unverified_candidate_goes_to_existing_blocking_review(self):
        app_id = uuid4()
        candidate = {
            "id": app_id,
            "canonical_name": "Example App",
            "normalized_name": "example app",
            "identity_key": "name:example-app",
            "canonical_domain": None,
            "website_url": None,
            "metadata": {},
        }
        investigation_id, run_id = self.create_run(
            submitted_input="Example App",
            candidate=candidate,
            submitted_url="https://example.com/oauth/start?client_secret=hidden",
        )
        repository, lease = self.claim(run_id)
        def diagnostic_verifier(context):
            context["diagnostics_callback"]({
                "diagnostic_version": "identity.v1",
                "search_status": "partial",
                "successful_search_count": 2,
                "failed_search_count": 1,
                "resolution_status": "needs_review",
                "resolution_reason": "no_unique_official_identity_passed_checks",
            })
            return None

        async def fake_homepage_fetch(url, *, budget):
            return WorkerFetchResult(
                requested_url=url,
                final_url="https://login.example.net/callback?code=private",
                status_code=200,
                headers={"content-type": "text/html; charset=utf-8"},
                body=b"<html><title>Example App</title></html>",
                redirects_followed=1,
            )

        orchestrator = build_investigation_orchestrator(
            repository,
            later_stage_handlers=completed_later_stage_handlers(),
            identity_verifier=diagnostic_verifier,
            fetcher=fake_homepage_fetch,
        )

        result = await orchestrator.run(lease)
        self.assertEqual(result.status, "needs_review")
        self.assertEqual(result.halted_stage, "application_resolution")
        self.assertEqual(result.stage_result.status, "needs_review")
        self.assertIsNotNone(result.stage_result.review_id)

        with admin_connection() as connection:
            linked = connection.execute(
                "SELECT application_id FROM private.oauth_investigations WHERE id=%s",
                (investigation_id,),
            ).fetchone()[0]
            run = connection.execute(
                "SELECT status,worker_id,lease_expires_at FROM private.oauth_investigation_runs WHERE id=%s",
                (run_id,),
            ).fetchone()
            stage_row = connection.execute(
                """
                SELECT status,output_json,review_state
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='application_resolution'
                """,
                (run_id,),
            ).fetchone()
            events = connection.execute(
                "SELECT event_type FROM private.oauth_investigation_events WHERE run_id=%s ORDER BY sequence_number",
                (run_id,),
            ).fetchall()

        self.assertIsNone(linked)
        self.assertEqual(run[0], "needs_review")
        self.assertIsNone(run[1])
        self.assertIsNone(run[2])
        self.assertEqual(stage_row[0], "needs_review")
        self.assertEqual(stage_row[1]["resolution_status"], "needs_review")
        self.assertEqual(stage_row[1]["identity_diagnostics"]["search_status"], "partial")
        persisted_fetch = stage_row[1]["fetch_observation"]
        self.assertEqual(persisted_fetch["requested_host"], "example.com")
        self.assertEqual(persisted_fetch["final_host"], "login.example.net")
        self.assertEqual(persisted_fetch["http_status"], 200)
        self.assertTrue(persisted_fetch["reachable"])
        serialized_fetch = json.dumps(persisted_fetch)
        for sensitive in ("client_secret", "hidden", "/oauth", "callback", "code", "private"):
            self.assertNotIn(sensitive, serialized_fetch)
        review = stage_row[2]["reviews"][0]
        self.assertEqual(review["review_type"], "application_identity")
        self.assertEqual(review["status"], "pending")
        self.assertEqual(review["required_input"]["inputs"][0]["input_type"], "single_select")
        self.assertEqual(
            [row[0] for row in events],
            [
                "investigation.created",
                "investigation.started",
                "stage.started",
                "review.required",
                "stage.needs_review",
                "investigation.needs_review",
            ],
        )

    async def test_creates_new_canonical_record_only_from_verified_official_evidence(self):
        investigation_id, run_id = self.create_run(submitted_input="Brand New App")
        repository, lease = self.claim(run_id)
        identity = VerifiedApplicationIdentity(
            canonical_name="Brand New App",
            website_url="https://brandnew.example/",
            evidence=tuple(
                official_evidence("brandnew.example")
                + [official_developer_evidence("brandnew.example")]
            ),
            developer_url="https://docs.brandnew.example/",
            aliases=("Brand New",),
        )
        def diagnostic_verifier(context):
            context["diagnostics_callback"]({
                "diagnostic_version": "identity.v1",
                "search_status": "succeeded",
                "successful_search_count": 3,
                "failed_search_count": 0,
                "resolution_status": "verified",
                "resolution_reason": "official_homepage_and_linked_developer_docs_verified",
            })
            return identity

        orchestrator = build_investigation_orchestrator(
            repository,
            later_stage_handlers=completed_later_stage_handlers(),
            identity_verifier=diagnostic_verifier,
            fetcher=FakeDocumentationFetcher(),
            evidence_client=FakeEvidenceExtractor(),
        )

        result = await orchestrator.run(lease)
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.completed_stages, STAGE_ORDER[:8])
        self.assertEqual(result.halted_stage, "guide_publication")

        with admin_connection() as connection:
            linked = connection.execute(
                "SELECT application_id FROM private.oauth_investigations WHERE id=%s",
                (investigation_id,),
            ).fetchone()[0]
            app = connection.execute(
                """
                SELECT canonical_name,identity_key,canonical_domain,metadata
                FROM private.oauth_applications WHERE id=%s
                """,
                (linked,),
            ).fetchone()
            count = connection.execute(
                "SELECT count(*) FROM private.oauth_applications WHERE identity_key='domain:v1:brandnew.example'"
            ).fetchone()[0]

        self.assertIsNotNone(linked)
        self.assertEqual(app[0], "Brand New App")
        self.assertEqual(app[1], "domain:v1:brandnew.example")
        self.assertEqual(app[2], "brandnew.example")
        self.assertEqual(app[3]["identity_policy_version"], "domain.v1")
        self.assertEqual(count, 1)



    async def test_synthetic_pipeline_automatically_publishes_stage_eight_validated_guide(self):
        app_id = uuid4()
        app_suffix = uuid4().hex[:8]
        app_name = f"Example App {app_suffix}"
        domain = f"e2e-{app_suffix}.example.com"
        candidate = {
            "id": app_id,
            "canonical_name": app_name,
            "normalized_name": app_name.lower(),
            "identity_key": f"domain:v1:{domain}",
            "canonical_domain": domain,
            "website_url": f"https://{domain}/",
            "developer_url": f"https://docs.{domain}/",
            "metadata": {
                "identity_policy_version": "domain.v1",
                "identity_evidence": official_evidence(domain=domain)
                + [official_developer_evidence(domain=domain)],
                "application_variants": [],
            },
        }
        investigation_id, run_id = self.create_run(
            submitted_input=app_name,
            candidate=candidate,
        )

        class FakeComposioDirectoryFetcher:
            async def __call__(self, url, *, api_key):
                if "/toolkits?" in url:
                    body = {
                        "items": [{
                            "slug": "example-app",
                            "name": app_name,
                            "meta": {"app_url": f"https://{domain}"},
                        }],
                        "next_cursor": None,
                    }
                else:
                    body = {
                        "slug": "example-app",
                        "name": app_name,
                        "meta": {"app_url": f"https://{domain}"},
                        "composio_managed_auth_schemes": ["oauth2"],
                        "composio_managed_auth": [{
                            "managed_app_id": "managed-example-ci",
                            "is_default": True,
                            "mode": "OAUTH2",
                            "scopes": {"available": ["read"]},
                            "client_secret": "must-not-be-persisted",
                        }],
                    }
                return type("Response", (), {
                    "status_code": 200,
                    "body": json.dumps(body).encode(),
                    "content_type": "application/json",
                })()

        class FakeOAuthDocumentationFetcher:
            async def __call__(self, url, *, budget, allowed_redirect_hosts):
                return WorkerFetchResult(
                    requested_url=url,
                    final_url=url,
                    status_code=200,
                    headers={"content-type": "text/html; charset=utf-8"},
                    body=(
                        b"<html><head><title>Example OAuth Setup</title></head><body>"
                        b"Use the OAuth 2.0 authorization code flow. "
                        b"Register the callback URL https://app.example.com/callback. "
                        b'<a href="/oauth/setup">OAuth setup</a></body></html>'
                    ),
                    redirects_followed=0,
                )

        class EvidenceExtractorWithSyntheticClaim:
            api_key = "synthetic-ci-key"
            fetcher = None
            model = "synthetic-evidence-extractor"

            async def extract(self, _application, sources):
                quote = "Use the OAuth 2.0 authorization code flow."
                # Stage 4 must provide a claim for each provider-documentation
                # source included in this synthetic end-to-end scenario. The
                # fake fetcher returns the same controlled excerpt for every
                # discovered documentation URL, so the exact quotation is
                # present in each source. Composio Stage 3 sources are not
                # passed to the provider-documentation evidence extractor.
                claims = []
                for index, source in enumerate(sources, start=1):
                    claims.append({
                        "claim_key": (
                            "oauth_flow.authorization_code"
                            if index == 1
                            else f"oauth_flow.authorization_code.source_{index}"
                        ),
                        "claim_type": "oauth_flow",
                        "claim_text": quote,
                        "evidence_status": "verified",
                        "evidence_level": "official_documentation",
                        "confidence": "high",
                        "verification": "verified",
                        "contradiction_group": "",
                        "source_evidence": [{
                            "source_id": str(source.source_id),
                            "quote": quote,
                            "location": "OAuth setup",
                            "support_type": "direct",
                        }],
                    })
                return {"claims": claims, "limitations": []}

        async def synthetic_guide_composer(_context, _schema):
            return draft()

        composio_client = ComposioManagedOAuthClient(
            "synthetic-ci-key",
            fetcher=FakeComposioDirectoryFetcher(),
        )
        worker_settings = WorkerSettings(
            database_url=self.worker_database_url,
            worker_id=f"ci-nine-stage-e2e-{uuid4().hex[:12]}",
            lease_duration_seconds=3600,
            poll_interval_seconds=0.2,
            renewal_interval_seconds=10.0,
            renewal_timeout_seconds=3.0,
            composio_api_key="synthetic-ci-key",
        )
        consumer = build_production_consumer(
            worker_settings,
            fetcher=FakeOAuthDocumentationFetcher(),
            composio_client=composio_client,
            evidence_client=EvidenceExtractorWithSyntheticClaim(),
            browser_executor_factory=FakeBrowserExecutor,
            guide_composer=synthetic_guide_composer,
        )

        self.assertTrue(await consumer.run_once())

        expected_contracts = {
            "application_resolution": "application_resolution.output.v1",
            "documentation_discovery": "documentation_discovery.output.v1",
            "managed_oauth_lookup": "managed_oauth_lookup.output.v1",
            "evidence_extraction": "evidence_extraction.output.v1",
            "test_planning": "test_planning.output.v1",
            "browser_execution": "browser_execution.output.v1",
            "guide_composition": "guide_composition.output.v1",
            "guide_validation": "guide_validation.output.v1",
            "guide_publication": "guide_publication.output.v1",
        }
        with admin_connection() as connection:
            run = connection.execute(
                """
                SELECT status,completed_at,worker_id,lease_expires_at
                FROM private.oauth_investigation_runs WHERE id=%s
                """,
                (run_id,),
            ).fetchone()
            stage_rows = connection.execute(
                """
                SELECT stage_name,status,output_json
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s ORDER BY created_at,id
                """,
                (run_id,),
            ).fetchall()
            events = connection.execute(
                """
                SELECT event_type,payload FROM private.oauth_investigation_events
                WHERE run_id=%s ORDER BY sequence_number
                """,
                (run_id,),
            ).fetchall()
            test_rows = connection.execute(
                """
                SELECT status FROM private.oauth_test_runs
                WHERE run_id=%s ORDER BY created_at,id
                """,
                (run_id,),
            ).fetchall()
            published = connection.execute(
                """
                SELECT version_number,source_run_id,guide_json,content_hash
                FROM private.oauth_guide_versions
                WHERE investigation_id=%s ORDER BY version_number
                """,
                (investigation_id,),
            ).fetchall()

        self.assertEqual(
            run[0],
            "completed",
            msg=f"stage_rows={[(row[0], row[1]) for row in stage_rows]}; events={[(row[0], row[1]) for row in events[-5:]]}",
        )
        self.assertIsNotNone(run[1])
        self.assertIsNone(run[2])
        self.assertIsNone(run[3])
        self.assertEqual({row[0] for row in stage_rows}, set(STAGE_ORDER))
        self.assertEqual(len(stage_rows), 9)
        for stage_name, status, output in stage_rows:
            self.assertEqual(status, "completed", stage_name)
            self.assertEqual(output["contract_version"], expected_contracts[stage_name], stage_name)

        event_types = [row[0] for row in events]
        for stage_name in STAGE_ORDER:
            self.assertGreaterEqual(
                sum(
                    1 for event_type, payload in events
                    if event_type == "stage.started" and payload.get("stage_name") == stage_name
                ),
                1,
            )
            self.assertGreaterEqual(
                sum(
                    1 for event_type, payload in events
                    if event_type == "stage.completed" and payload.get("stage_name") == stage_name
                ),
                1,
            )
        self.assertEqual(event_types[-1], "investigation.completed")
        self.assertEqual(events[-1][1]["completed_stages"], list(STAGE_ORDER))
        self.assertTrue(any(row[0] == "completed" for row in test_rows))
        self.assertIn("test.completed", event_types)

        # A valid Stage 8 result is published automatically by Stage 9.
        self.assertEqual(len(published), 1)
        self.assertEqual(str(published[0][1]), str(run_id))
        self.assertEqual(published[0][0], 1)
        publication_rows = [
            output for name, status, output in stage_rows
            if name == "guide_publication" and status == "completed"
        ]
        self.assertEqual(len(publication_rows), 1)
        self.assertEqual(publication_rows[0]["publication_status"], "published")
        self.assertTrue(publication_rows[0]["guide_version_id"])
        validation_rows = [
            output for name, status, output in stage_rows
            if name == "guide_validation" and status == "completed"
        ]
        self.assertEqual(len(validation_rows), 1)
        self.assertEqual(validation_rows[0]["validation_status"], "valid")
        self.assertNotIn("must-not-be-persisted", json.dumps(validation_rows[0]))


if __name__ == "__main__":
    unittest.main()
