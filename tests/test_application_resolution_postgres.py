"""Disposable PostgreSQL tests for the Application Resolution stage.

All rows are synthetic and all worker connections authenticate directly as
oauth_worker against the ephemeral PostgreSQL service used by CI.
"""
from __future__ import annotations

import asyncio
import json
import os
import unittest
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from oauth_investigation_api.worker.application_resolution import (
    ApplicationResolutionStage,
    ApplicationResolutionStaleReviewError,
    VerifiedApplicationIdentity,
)
from oauth_investigation_api.worker.official_identity import (
    OfficialIdentityVerifier,
    SearchSource,
)
from oauth_investigation_api.worker.lease import WorkerLeaseRepository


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


class ApplicationResolutionPostgresTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        required = ("PGHOST", "PGDATABASE", "PGUSER", "PGPASSWORD")
        if not all(os.environ.get(name) for name in required):
            raise unittest.SkipTest("Disposable PostgreSQL CI environment is not configured.")
        cls.worker_database_url = worker_dsn()

    def create_run(self, submitted_input="Example App", candidate=None):
        investigation_id = uuid4()
        run_id = uuid4()
        trace_id = uuid4()
        event_id = uuid4()
        with admin_connection() as connection:
            connection.execute(
                """
                INSERT INTO private.oauth_investigations
                    (id, submitted_input, scenario_input)
                VALUES (%s, %s, '{}'::jsonb)
                """,
                (investigation_id, submitted_input),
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
                         website_url,aliases,metadata)
                    VALUES (%s,%s,%s,%s,%s,%s,'[]'::jsonb,%s::jsonb)
                    """,
                    (
                        candidate["id"],
                        candidate["canonical_name"],
                        candidate["normalized_name"],
                        candidate["identity_key"],
                        candidate["canonical_domain"],
                        candidate["website_url"],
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
            "canonical_name": "Verified Existing App",
            "normalized_name": "verified existing app",
            "identity_key": "domain:v1:verified-existing.test",
            "canonical_domain": "verified-existing.test",
            "website_url": "https://verified-existing.test/",
            "metadata": {
                "identity_policy_version": "domain.v1",
                "identity_evidence": official_evidence("verified-existing.test"),
                "application_variants": [],
            },
        }
        investigation_id, run_id = self.create_run(
            submitted_input="Verified Existing App", candidate=candidate
        )
        repository, lease = self.claim(run_id)
        stage = ApplicationResolutionStage(
            repository,
            fetcher=lambda *args, **kwargs: self.fail("No network fetch expected."),
        )

        result = await stage.execute(lease)
        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.application_id, app_id)
        self.assertIsNone(result.review_id)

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
        self.assertEqual(stage_row[2]["identity_key"], "domain:v1:verified-existing.test")
        self.assertEqual(
            [row[1] for row in events],
            ["investigation.created", "investigation.started", "stage.started", "stage.completed"],
        )
        self.assertEqual(events[-1][3], events[-2][0])
        self.assertEqual(events[-1][2], events[-2][2])

    async def test_unverified_candidate_goes_to_existing_blocking_review(self):
        app_id = uuid4()
        candidate = {
            "id": app_id,
            "canonical_name": "Unverified Candidate App",
            "normalized_name": "unverified candidate app",
            "identity_key": "name:example-app",
            "canonical_domain": None,
            "website_url": None,
            "metadata": {},
        }
        investigation_id, run_id = self.create_run(
            submitted_input="Unverified Candidate App", candidate=candidate
        )
        repository, lease = self.claim(run_id)
        stage = ApplicationResolutionStage(
            repository,
            fetcher=lambda *args, **kwargs: self.fail("No network fetch expected."),
        )

        result = await stage.execute(lease)
        self.assertEqual(result.status, "needs_review")
        self.assertIsNone(result.application_id)
        self.assertIsNotNone(result.review_id)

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

    async def test_stage_creates_identity_from_deterministically_verified_homepage_and_docs(self):
        investigation_id, run_id = self.create_run(
            submitted_input="Verified New App"
        )
        homepage_url = "https://verified-new-app.test/"
        docs_url = "https://verified-new-app.test/developers/oauth"
        homepage_body = b"""
        <html><head>
          <title>Verified New App</title>
          <meta property="og:site_name" content="Verified New App">
          <link rel="canonical" href="https://verified-new-app.test/">
        </head><body>
          <a href="/developers/oauth">Developer documentation</a>
        </body></html>
        """
        docs_body = b"""
        <html><head>
          <title>Verified New App Developer Documentation</title>
          <meta property="og:site_name" content="Verified New App">
        </head><body>OAuth setup</body></html>
        """

        class Searcher:
            async def search(self, application_name):
                self.query = application_name
                return (SearchSource(homepage_url, "Verified New App official website"),)

        class Fetcher:
            async def __call__(self, url, *, budget):
                if url == homepage_url:
                    body = homepage_body
                elif url == docs_url:
                    body = docs_body
                else:
                    raise AssertionError(f"Unexpected identity source URL: {url}")
                return SimpleNamespace(
                    requested_url=url,
                    final_url=url,
                    status_code=200,
                    headers={"content-type": "text/html; charset=utf-8"},
                    body=body,
                    redirects_followed=0,
                )

        searcher = Searcher()
        fetcher = Fetcher()
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)
        repository, lease = self.claim(run_id)
        stage = ApplicationResolutionStage(
            repository,
            identity_verifier=verifier,
            fetcher=fetcher,
        )

        result = await stage.execute(lease)
        self.assertEqual(result.status, "resolved")
        self.assertIsNotNone(result.application_id)
        self.assertEqual(searcher.query, "Verified New App")

        with admin_connection() as connection:
            app = connection.execute(
                """
                SELECT canonical_name,identity_key,canonical_domain,website_url,
                       developer_url,metadata
                FROM private.oauth_applications WHERE id=%s
                """,
                (result.application_id,),
            ).fetchone()
            linked = connection.execute(
                "SELECT application_id FROM private.oauth_investigations WHERE id=%s",
                (investigation_id,),
            ).fetchone()[0]
            stage_output = connection.execute(
                """
                SELECT output_json FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='application_resolution'
                """,
                (run_id,),
            ).fetchone()[0]

        self.assertEqual(app[0], "Verified New App")
        self.assertEqual(app[1], "domain:v1:verified-new-app.test")
        self.assertEqual(app[2], "verified-new-app.test")
        self.assertEqual(app[3], homepage_url)
        self.assertEqual(app[4], docs_url)
        self.assertEqual(app[5]["identity_policy_version"], "domain.v1")
        self.assertEqual(
            [item["evidence_type"] for item in app[5]["identity_evidence"]],
            ["official_website", "official_developer_documentation"],
        )
        self.assertEqual(linked, result.application_id)
        self.assertEqual(stage_output["resolution_status"], "resolved")
        self.assertEqual(stage_output["identity_key"], "domain:v1:verified-new-app.test")

    async def test_creates_new_canonical_record_only_from_verified_official_evidence(self):
        investigation_id, run_id = self.create_run(submitted_input="Brand New App")
        repository, lease = self.claim(run_id)
        identity = VerifiedApplicationIdentity(
            canonical_name="Brand New App",
            website_url="https://brandnew.example/",
            evidence=tuple(official_evidence("brandnew.example")),
            aliases=("Brand New",),
        )
        stage = ApplicationResolutionStage(
            repository,
            identity_verifier=lambda context: identity,
            fetcher=lambda *args, **kwargs: self.fail("No user URL was submitted."),
        )

        result = await stage.execute(lease)
        self.assertEqual(result.status, "resolved")
        self.assertIsNotNone(result.application_id)

        with admin_connection() as connection:
            app = connection.execute(
                """
                SELECT canonical_name,identity_key,canonical_domain,metadata
                FROM private.oauth_applications WHERE id=%s
                """,
                (result.application_id,),
            ).fetchone()
            linked = connection.execute(
                "SELECT application_id FROM private.oauth_investigations WHERE id=%s",
                (investigation_id,),
            ).fetchone()[0]
            count = connection.execute(
                "SELECT count(*) FROM private.oauth_applications WHERE identity_key='domain:v1:brandnew.example'"
            ).fetchone()[0]

        self.assertEqual(app[0], "Brand New App")
        self.assertEqual(app[1], "domain:v1:brandnew.example")
        self.assertEqual(app[2], "brandnew.example")
        self.assertEqual(app[3]["identity_policy_version"], "domain.v1")
        self.assertEqual(linked, result.application_id)
        self.assertEqual(count, 1)


    def complete_review(self, investigation_id, review_id, choice, summary, *, idem):
        response = {
            "resolution": "selected_option",
            "decision": choice,
            "submitted_inputs": {"application_choice": choice},
            "resolution_summary": summary,
        }
        with admin_connection() as connection:
            connection.execute("SET SESSION AUTHORIZATION oauth_api")
            row = connection.execute(
                """
                SELECT api_response
                FROM private.oauth_respond_to_review(
                    %s,%s,'complete',%s::jsonb,%s,%s
                )
                """,
                (
                    investigation_id,
                    review_id,
                    json.dumps(response),
                    idem,
                    ("a" if idem.endswith("a") else "b") * 64,
                ),
            ).fetchone()
            connection.execute("RESET SESSION AUTHORIZATION")
        return row[0]

    async def test_human_candidate_selection_revalidates_official_evidence_and_is_idempotent(self):
        selected_id = uuid4()
        other_id = uuid4()
        first = {
            "id": selected_id,
            "canonical_name": "Human Review App",
            "normalized_name": "human review app",
            "identity_key": "domain:v1:example-candidate.test",
            "canonical_domain": "example-candidate.test",
            "website_url": "https://example-candidate.test/",
            "metadata": {
                "identity_policy_version": "domain.v1",
                "identity_evidence": official_evidence("example-candidate.test"),
                "application_variants": [],
            },
        }
        investigation_id, run_id = self.create_run(
            submitted_input="Human Review App", candidate=first
        )
        with admin_connection() as connection:
            connection.execute(
                """
                INSERT INTO private.oauth_applications
                    (id,canonical_name,normalized_name,identity_key,canonical_domain,
                     website_url,aliases,metadata)
                VALUES (%s,'Human Review App','human review app','domain:v1:example-other.test',
                        'example-other.test','https://example-other.test/','[]'::jsonb,%s::jsonb)
                """,
                (
                    other_id,
                    json.dumps({
                        "identity_policy_version": "domain.v1",
                        "identity_evidence": official_evidence("example-other.test"),
                        "application_variants": [],
                    }),
                ),
            )

        repository, first_lease = self.claim(run_id)
        stage = ApplicationResolutionStage(
            repository,
            fetcher=lambda *args, **kwargs: self.fail("No website URL was submitted."),
        )
        first_result = await stage.execute(first_lease)
        self.assertEqual(first_result.status, "needs_review")
        self.assertIsNotNone(first_result.review_id)

        with admin_connection() as connection:
            state = connection.execute(
                """
                SELECT review_state FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='application_resolution'
                ORDER BY attempt_number DESC LIMIT 1
                """,
                (run_id,),
            ).fetchone()[0]
        self.assertEqual(state["reviews"][0]["status"], "pending")

        # API 9 must reject a stale/foreign option before consuming the review.
        foreign_choice = str(uuid4())
        with self.assertRaises(psycopg.Error) as invalid_choice_error:
            with admin_connection() as connection:
                connection.execute("SET SESSION AUTHORIZATION oauth_api")
                connection.execute(
                    """
                    SELECT * FROM private.oauth_respond_to_review(
                        %s,%s,'complete',
                        %s::jsonb,'foreign-choice-key',%s
                    )
                    """,
                    (
                        investigation_id,
                        first_result.review_id,
                        json.dumps({
                            "resolution": "selected_option",
                            "decision": foreign_choice,
                            "submitted_inputs": {"application_choice": foreign_choice},
                            "resolution_summary": "A stale candidate choice.",
                        }),
                        "c" * 64,
                    ),
                )
        self.assertEqual(invalid_choice_error.exception.sqlstate, "22023")
        with admin_connection() as connection:
            still_pending = connection.execute(
                """
                SELECT review_state->'reviews'->0->>'status'
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='application_resolution'
                ORDER BY attempt_number DESC LIMIT 1
                """,
                (run_id,),
            ).fetchone()[0]
        self.assertEqual(still_pending, "pending")

        self.complete_review(
            investigation_id,
            first_result.review_id,
            str(selected_id),
            "I mean the verified Example App at example-candidate.test.",
            idem="candidate-selection-a",
        )
        resumed_repository, resumed_lease = self.claim(run_id)
        resumed_stage = ApplicationResolutionStage(
            resumed_repository,
            fetcher=lambda *args, **kwargs: self.fail("No website URL was submitted."),
        )
        result = await resumed_stage.execute(resumed_lease)
        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.application_id, selected_id)
        self.assertEqual(result.reason, "existing_application_reused")

        # A repeated stage invocation returns the immutable result without adding
        # another attempt, link, or lifecycle event.
        repeated = await resumed_stage.execute(resumed_lease)
        self.assertEqual(repeated.application_id, selected_id)
        with admin_connection() as connection:
            linked = connection.execute(
                "SELECT application_id FROM private.oauth_investigations WHERE id=%s",
                (investigation_id,),
            ).fetchone()[0]
            attempts = connection.execute(
                """
                SELECT count(*) FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='application_resolution'
                """,
                (run_id,),
            ).fetchone()[0]
            completed_events = connection.execute(
                """
                SELECT count(*) FROM private.oauth_investigation_events
                WHERE run_id=%s AND event_type='stage.completed'
                """,
                (run_id,),
            ).fetchone()[0]
        self.assertEqual(linked, selected_id)
        self.assertEqual(attempts, 2)
        self.assertEqual(completed_events, 1)

    async def test_none_of_these_url_is_fetched_but_never_trusted_and_stale_snapshot_is_rejected(self):
        investigation_id, run_id = self.create_run(submitted_input="New Product")
        repository, lease = self.claim(run_id)
        initial = ApplicationResolutionStage(
            repository,
            fetcher=lambda *args, **kwargs: self.fail("No URL before human review."),
        )
        review = await initial.execute(lease)
        self.assertEqual(review.status, "needs_review")

        self.complete_review(
            investigation_id,
            review.review_id,
            "none_of_these",
            "https://new-product.example/",
            idem="none-of-these-a",
        )
        resumed_repository, resumed_lease = self.claim(run_id)
        requested = "https://new-product.example/"

        async def mutate_review_then_fetch(url, *, budget):
            self.assertEqual(url, requested)
            with admin_connection() as connection:
                connection.execute(
                    """
                    UPDATE private.oauth_investigation_stage_runs
                    SET review_state=review_state || '{"ci_race_marker":true}'::jsonb
                    WHERE run_id=%s AND stage_name='application_resolution'
                      AND attempt_number=1
                    """,
                    (run_id,),
                )
            return SimpleNamespace(
                final_url=requested,
                status_code=200,
                headers={"content-type": "text/html"},
            )

        racing_stage = ApplicationResolutionStage(
            resumed_repository,
            fetcher=mutate_review_then_fetch,
        )
        with self.assertRaises(ApplicationResolutionStaleReviewError):
            await racing_stage.execute(resumed_lease)

        # Retry with the current persisted snapshot. Reachability is recorded as
        # unverified evidence and cannot create or link a canonical application.
        fetched_urls = []

        async def reachable_fetch(url, *, budget):
            fetched_urls.append(url)
            return SimpleNamespace(
                final_url=requested,
                status_code=200,
                headers={"content-type": "text/html"},
            )

        retry_stage = ApplicationResolutionStage(
            resumed_repository,
            fetcher=reachable_fetch,
        )
        result = await retry_stage.execute(resumed_lease)
        self.assertEqual(result.status, "needs_review")
        self.assertEqual(fetched_urls, [requested])

        with admin_connection() as connection:
            linked = connection.execute(
                "SELECT application_id FROM private.oauth_investigations WHERE id=%s",
                (investigation_id,),
            ).fetchone()[0]
            output = connection.execute(
                """
                SELECT output_json FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='application_resolution'
                ORDER BY attempt_number DESC LIMIT 1
                """,
                (run_id,),
            ).fetchone()[0]
            created = connection.execute(
                """
                SELECT count(*) FROM private.oauth_applications
                WHERE identity_key='domain:v1:new-product.example'
                """
            ).fetchone()[0]
        self.assertIsNone(linked)
        self.assertEqual(created, 0)
        self.assertEqual(output["resolution_status"], "needs_review")
        self.assertEqual(output["identity_evidence"][0]["source_url"], requested)
        self.assertEqual(output["identity_evidence"][0]["verification_status"], "not_verified")
        self.assertIn("does not establish official ownership", output["identity_evidence"][0]["notes"])


if __name__ == "__main__":
    unittest.main()
