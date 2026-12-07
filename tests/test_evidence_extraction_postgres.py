"""Disposable PostgreSQL persistence tests for Phase 2.4 Evidence Extraction."""
from __future__ import annotations

import json
import os
import unittest
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from oauth_investigation_api.worker.evidence_extraction import (
    EvidenceExtractionStage,
)
from oauth_investigation_api.worker.lease import WorkerLeaseRepository


CI_WORKER_PASSWORD = "oauth-worker-evidence-ci-only"
SOURCE_EXCERPT = (
    "Use the OAuth 2.0 authorization code flow. "
    "Register the callback URL https://app.example.com/callback."
)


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


class FakeEvidenceExtractor:
    api_key = "fake-ci-key"
    model = "fake-evidence-model"
    fetcher = None

    def __init__(self, source_id):
        self.source_id = str(source_id)

    async def extract(self, application, sources):
        assert len(sources) == 1
        assert str(sources[0].source_id) == self.source_id
        return {
            "claims": [{
                "claim_key": "oauth_flow.authorization_code",
                "claim_type": "oauth_flow",
                "claim_text": "The provider supports the OAuth 2.0 authorization code flow.",
                "evidence_status": "verified",
                "evidence_level": "official_documentation",
                "confidence": "high",
                "verification": "verified",
                "contradiction_group": "",
                "source_evidence": [{
                    "source_id": self.source_id,
                    "quote": "Use the OAuth 2.0 authorization code flow.",
                    "location": "OAuth setup",
                    "support_type": "direct",
                }],
            }],
            "limitations": [],
        }


class EvidenceExtractionPostgresTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        required = ("PGHOST", "PGDATABASE", "PGUSER", "PGPASSWORD")
        if not all(os.environ.get(name) for name in required):
            raise unittest.SkipTest("Disposable PostgreSQL CI environment is not configured.")
        cls.worker_database_url = worker_dsn()

    def create_run(self):
        investigation_id, run_id, application_id = uuid4(), uuid4(), uuid4()
        domain = f"evidence-{uuid4().hex}.example"
        trace_id, event_id = uuid4(), uuid4()
        source_url = f"https://{domain}/docs/oauth"
        with admin_connection() as connection:
            connection.execute(
                """
                INSERT INTO private.oauth_applications
                    (id,canonical_name,normalized_name,identity_key,canonical_domain,
                     website_url,developer_url,aliases,metadata)
                VALUES (%s,'Example App','example app',%s,%s,%s,%s,'[]'::jsonb,'{}'::jsonb)
                """,
                (
                    application_id,
                    f"domain:v1:{domain}",
                    domain,
                    f"https://{domain}/",
                    f"https://{domain}/docs",
                ),
            )
            connection.execute(
                """
                INSERT INTO private.oauth_investigations
                    (id,application_id,submitted_input,scenario_input)
                VALUES (%s,%s,'Example App','{}'::jsonb)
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
            stage_insert = connection.execute(
                """
                INSERT INTO private.oauth_investigation_stage_runs
                    (run_id,stage_name,attempt_number,status,input_json,output_json,
                     started_at,completed_at)
                VALUES (%s,'documentation_discovery',1,'completed','{}'::jsonb,
                        '{}'::jsonb,clock_timestamp(),clock_timestamp())
                RETURNING id
                """,
                (run_id,),
            ).fetchone()
            discovery_stage_id = stage_insert[0]
            source_insert = connection.execute(
                """
                INSERT INTO private.oauth_guide_sources
                    (investigation_id,run_id,stage_run_id,source_url,canonical_url,title,
                     source_authority,retrieval_status,http_status,retrieved_at,content_hash,
                     content_excerpt,metadata)
                VALUES (%s,%s,%s,%s,%s,'OAuth setup','official','retrieved',200,
                        clock_timestamp(),%s,%s,%s::jsonb)
                RETURNING id
                """,
                (
                    investigation_id,
                    run_id,
                    discovery_stage_id,
                    source_url,
                    source_url,
                    "b" * 64,
                    SOURCE_EXCERPT,
                    json.dumps({
                        "contract_version": "documentation_discovery.output.v1",
                        "document_category": "oauth_setup",
                        "content_type": "text/html",
                    }),
                ),
            ).fetchone()
            source_id = source_insert[0]
            discovery_output = {
                "contract_version": "documentation_discovery.output.v1",
                "discovery_status": "completed",
                "application": {
                    "application_id": str(application_id),
                    "canonical_name": "Example App",
                    "canonical_domain": domain,
                },
                "sources": [{
                    "source_id": str(source_id),
                    "url": source_url,
                    "title": "OAuth setup",
                    "category": "oauth_setup",
                    "authority": "official",
                    "retrieval_status": "retrieved",
                    "content_hash": "b" * 64,
                }],
                "coverage": {},
                "limitations": [],
            }
            connection.execute(
                """
                UPDATE private.oauth_investigation_stage_runs
                SET output_json=%s::jsonb WHERE id=%s
                """,
                (json.dumps(discovery_output), discovery_stage_id),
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
        return investigation_id, run_id, source_id

    async def test_persists_claims_sources_and_evidence_events(self):
        investigation_id, run_id, source_id = self.create_run()
        repository = WorkerLeaseRepository(
            self.worker_database_url,
            f"ci-evidence-{uuid4().hex[:12]}",
            lease_duration_seconds=3600,
        )
        lease = repository.claim_next()
        self.assertIsNotNone(lease)
        self.assertEqual(lease.run_id, run_id)

        stage = EvidenceExtractionStage(
            repository,
            client=FakeEvidenceExtractor(source_id),
        )
        result = await stage.execute(lease)
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.claim_count, 1)

        with admin_connection() as connection:
            stage_row = connection.execute(
                """
                SELECT status,input_json,output_json FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='evidence_extraction'
                """,
                (run_id,),
            ).fetchone()
            claims = connection.execute(
                """
                SELECT id,claim_key,claim_text,evidence_level,confidence,verification,source_refs
                FROM private.oauth_evidence_claims
                WHERE investigation_id=%s AND run_id=%s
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

        self.assertEqual(stage_row[0], "completed")
        self.assertEqual(stage_row[1]["contract_version"], "evidence_extraction.input.v1")
        output = stage_row[2]
        self.assertEqual(output["contract_version"], "evidence_extraction.output.v1")
        self.assertEqual(output["claim_count"], 1)
        self.assertEqual(output["claims"][0]["claim_id"], str(claims[0][0]))
        self.assertEqual(claims[0][1], "oauth_flow.authorization_code")
        self.assertEqual(claims[0][3], "official_documentation")
        self.assertEqual(claims[0][5], "verified")
        self.assertEqual(claims[0][6][0]["source_id"], str(source_id))
        event_types = [row[0] for row in events]
        self.assertIn("stage.started", event_types)
        self.assertIn("evidence.claim_created", event_types)
        self.assertIn("stage.completed", event_types)

    async def test_blocks_without_usable_documentation_excerpt(self):
        investigation_id, run_id, source_id = self.create_run()
        with admin_connection() as connection:
            connection.execute(
                """
                UPDATE private.oauth_guide_sources
                SET content_excerpt=NULL,retrieval_status='inaccessible'
                WHERE id=%s
                """,
                (source_id,),
            )
        repository = WorkerLeaseRepository(
            self.worker_database_url,
            f"ci-evidence-{uuid4().hex[:12]}",
            lease_duration_seconds=3600,
        )
        lease = repository.claim_next()
        self.assertIsNotNone(lease)
        self.assertEqual(lease.run_id, run_id)
        stage = EvidenceExtractionStage(
            repository,
            client=FakeEvidenceExtractor(source_id),
        )
        result = await stage.execute(lease)
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.claim_count, 0)
        with admin_connection() as connection:
            row = connection.execute(
                """
                SELECT status,output_json FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='evidence_extraction'
                """,
                (run_id,),
            ).fetchone()
            event_types = [
                item[0] for item in connection.execute(
                    "SELECT event_type FROM private.oauth_investigation_events WHERE run_id=%s",
                    (run_id,),
                ).fetchall()
            ]
        self.assertEqual(row[0], "blocked")
        self.assertEqual(row[1]["limitations"], ["no_retrieved_documentation_sources"])
        self.assertIn("stage.blocked", event_types)


if __name__ == "__main__":
    unittest.main()
