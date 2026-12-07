"""Disposable PostgreSQL persistence tests for Composio Managed OAuth Lookup."""
from __future__ import annotations

import asyncio
import json
import os
import unittest
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from oauth_investigation_api.worker.lease import WorkerLeaseRepository
from oauth_investigation_api.worker.managed_oauth_lookup import (
    ComposioManagedOAuthClient,
    ComposioManagedOAuthLookupStage,
    ManagedOAuthLookupError,
)

CI_WORKER_PASSWORD = "oauth-worker-managed-oauth-ci-only"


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


def toolkit_search(domain):
    return {
        "items": [{
            "slug": "github",
            "name": "GitHub",
            "meta": {"app_url": f"https://{domain}"},
        }],
        "next_cursor": None,
    }


def toolkit_detail(domain):
    return {
        "slug": "github",
        "name": "GitHub",
        "meta": {"app_url": f"https://{domain}"},
        "composio_managed_auth_schemes": ["oauth2"],
        "composio_managed_auth": [{
            "managed_app_id": "ma_ci_fixture",
            "is_default": True,
            "mode": "OAUTH2",
            "scopes": {"available": ["repo"]},
            "client_secret": "never-persist-this",
        }],
    }


class FakeComposioFetcher:
    def __init__(self, domain):
        self.domain = domain

    async def __call__(self, url, *, api_key):
        body = toolkit_search(self.domain) if "/toolkits?" in url else toolkit_detail(self.domain)
        return type("Response", (), {
            "status_code": 200,
            "body": json.dumps(body).encode(),
            "content_type": "application/json",
        })()


class ManagedOAuthLookupPostgresTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        required = ("PGHOST", "PGDATABASE", "PGUSER", "PGPASSWORD")
        if not all(os.environ.get(name) for name in required):
            raise unittest.SkipTest("Disposable PostgreSQL CI environment is not configured.")
        cls.worker_database_url = worker_dsn()

    def create_run(self):
        investigation_id, run_id, application_id = uuid4(), uuid4(), uuid4()
        domain = f"github-{uuid4().hex}.example"
        trace_id, event_id = uuid4(), uuid4()
        evidence = [{
            "evidence_id": "official-site",
            "evidence_type": "official_website",
            "source_url": f"https://{domain}/",
            "source_title": "GitHub",
            "source_authority": "official",
            "verification_status": "verified",
            "supports": "canonical_domain",
            "observed_value": "github.com",
            "relationship": "official_product_domain",
            "retrieved_at": "2026-12-07T10:00:00Z",
            "content_hash": None,
            "notes": "Synthetic CI identity fixture.",
        }]
        with admin_connection() as connection:
            connection.execute(
                """
                INSERT INTO private.oauth_applications
                    (id,canonical_name,normalized_name,identity_key,canonical_domain,
                     website_url,developer_url,aliases,metadata)
                VALUES (%s,'GitHub','github',%s,%s,%s,NULL,'[]'::jsonb,%s::jsonb)
                """,
                (
                    application_id,
                    f"domain:v1:{domain}",
                    domain,
                    f"https://{domain}/",
                    json.dumps({
                        "identity_policy_version": "domain.v1",
                        "identity_evidence": evidence,
                    }),
                ),
            )
            connection.execute(
                """
                INSERT INTO private.oauth_investigations
                    (id,application_id,submitted_input,scenario_input)
                VALUES (%s,%s,'GitHub','{}'::jsonb)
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
        return investigation_id, run_id, domain

    async def test_rejects_tampered_persisted_identity_evidence(self):
        _, run_id, domain = self.create_run()
        with admin_connection() as connection:
            connection.execute(
                """
                UPDATE private.oauth_applications
                SET metadata=jsonb_set(
                    metadata,
                    '{identity_evidence,0,observed_value}',
                    '"attacker.example"'::jsonb
                )
                WHERE canonical_domain=%s
                """,
                (domain,),
            )
        repository = WorkerLeaseRepository(
            self.worker_database_url,
            f"ci-managed-oauth-{uuid4().hex[:12]}",
            lease_duration_seconds=3600,
        )
        lease = repository.claim_next()
        self.assertIsNotNone(lease)
        self.assertEqual(lease.run_id, run_id)
        stage = ComposioManagedOAuthLookupStage(
            repository, api_key="fake-ci-key",
            client=ComposioManagedOAuthClient("fake-ci-key", fetcher=FakeComposioFetcher(domain)),
        )
        with self.assertRaises(ManagedOAuthLookupError) as raised:
            stage._begin_stage(lease)
        self.assertEqual(
            raised.exception.reason_code, "verified_application_identity_mismatch"
        )

    async def test_persists_managed_oauth_result_sources_and_events(self):
        investigation_id, run_id, domain = self.create_run()
        repository = WorkerLeaseRepository(
            self.worker_database_url,
            f"ci-managed-oauth-{uuid4().hex[:12]}",
            lease_duration_seconds=3600,
        )
        lease = repository.claim_next()
        self.assertIsNotNone(lease)
        self.assertEqual(lease.run_id, run_id)
        client = ComposioManagedOAuthClient("fake-ci-key", fetcher=FakeComposioFetcher(domain))
        stage = ComposioManagedOAuthLookupStage(
            repository, api_key="fake-ci-key", client=client
        )
        result = await stage.execute(lease)
        self.assertEqual(result.status, "supported")
        self.assertEqual(result.toolkit_slug, "github")

        with admin_connection() as connection:
            stage_row = connection.execute(
                """
                SELECT input_json,output_json FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='managed_oauth_lookup'
                """,
                (run_id,),
            ).fetchone()
            sources = connection.execute(
                """
                SELECT source_url,source_authority,retrieval_status,content_hash,
                       content_excerpt,metadata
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

        self.assertEqual(stage_row[0]["contract_version"], "managed_oauth_lookup.input.v1")
        output = stage_row[1]
        self.assertEqual(output["contract_version"], "managed_oauth_lookup.output.v1")
        self.assertEqual(output["lookup_status"], "supported")
        self.assertEqual(output["toolkit"]["slug"], "github")
        self.assertEqual(len(output["sources"]), 2)
        self.assertTrue(all(item["source_id"] for item in output["sources"]))
        self.assertEqual(len(sources), 2)
        self.assertTrue(all(row[1] == "official" and row[2] == "retrieved" for row in sources))
        self.assertNotIn("never-persist-this", json.dumps(output))
        self.assertNotIn("never-persist-this", json.dumps(sources))
        event_types = [row[0] for row in events]
        self.assertIn("stage.started", event_types)
        self.assertIn("source.discovered", event_types)
        self.assertIn("source.retrieved", event_types)
        self.assertIn("stage.completed", event_types)
