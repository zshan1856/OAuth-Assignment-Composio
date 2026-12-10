"""API 5 read/redaction and sequence pagination against disposable PostgreSQL 17."""

import os
import unittest
from uuid import uuid4

import psycopg

from oauth_investigation_api.api1_models import InvestigationCreateRequest
from oauth_investigation_api.api1_repository import Api1Repository
from oauth_investigation_api.capabilities import token_hash
from oauth_investigation_api.api5_repository import Api5Repository


SENTINEL = "API5-DB-SENTINEL-MUST-NOT-LEAK"


@unittest.skipUnless(os.environ.get("PGHOST"), "Disposable PostgreSQL CI service is not configured")
class Api5RepositoryPostgresTests(unittest.TestCase):
    def test_run_event_history_is_redacted_and_sequence_paginated(self):
        database_url = (
            f"postgresql://{os.environ.get('PGUSER', 'postgres')}:"
            f"{os.environ.get('PGPASSWORD', 'postgres')}@"
            f"{os.environ.get('PGHOST', 'localhost')}:"
            f"{os.environ.get('PGPORT', '5432')}/"
            f"{os.environ.get('PGDATABASE', 'oauth_validation')}"
        )

        def connect_as_api(*args, **kwargs):
            connection = psycopg.connect(*args, **kwargs)
            connection.execute("SET SESSION AUTHORIZATION oauth_api")
            return connection

        created = Api1Repository(
            database_url,
            connect=connect_as_api,
        ).create_investigation(
            InvestigationCreateRequest(application_name=f"Synthetic API 5 {uuid4()}", official_website_url="https://synthetic.example/"),
            f"ci-api5-{uuid4()}",
            "A" * 43,
            package_version="0.1.0",
        )
        run_id = created["run_id"]
        event_ids = []
        try:
            with psycopg.connect(database_url) as connection:
                current = connection.execute(
                    "SELECT COALESCE(MAX(sequence_number), 0) FROM private.oauth_investigation_events WHERE run_id = %s",
                    (run_id,),
                ).fetchone()[0]
                for index in range(3):
                    event_id = uuid4()
                    event_ids.append(event_id)
                    event_idempotency_key = f"api5-event-idempotency-{index}-{uuid4()}"
                    connection.execute(
                        """
                        INSERT INTO private.oauth_investigation_events (
                            event_id, run_id, sequence_number, event_version,
                            event_type, trace_id, producer, payload, artifact_refs,
                            error, metadata, idempotency_key
                        )
                        VALUES (
                            %s, %s, %s, '1.0', 'source.retrieved', %s,
                            %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb,
                            %s::jsonb, %s
                        )
                        """,
                        (
                            event_id,
                            run_id,
                            current + index + 1,
                            uuid4(),
                            psycopg.types.json.Jsonb({
                                "producer_type": "browser_automation",
                                "producer_name": SENTINEL,
                                "producer_version": SENTINEL,
                            }),
                            psycopg.types.json.Jsonb({
                                "retrieval_status": "retrieved",
                                "http_status": 200,
                                "content_type": "application/json",
                                "source_url": f"https://user:pass@example.test/?key={SENTINEL}",
                                "excerpt": SENTINEL,
                            }),
                            psycopg.types.json.Jsonb([{"artifact_id": str(uuid4()), "url": SENTINEL}]),
                            psycopg.types.json.Jsonb({
                                "error_id": str(uuid4()),
                                "error_category": "source_retrieval_error",
                                "message": SENTINEL,
                                "error_code": SENTINEL,
                                "details": {"secret": SENTINEL},
                                "retryable": True,
                                "retry_after_seconds": 5,
                            }) if index == 2 else None,
                            psycopg.types.json.Jsonb({
                                "idempotency_key": event_idempotency_key,
                                "request_hash": SENTINEL,
                                "lease_capability_digest": SENTINEL,
                            }),
                            event_idempotency_key,
                        ),
                    )

            repository = Api5Repository(
                database_url,
                connect=connect_as_api,
                capability_hash=token_hash("A" * 43),
            )
            # API 1 created the initial event before these three API 5 fixtures.
            # Start after it so the assertions cover only the synthetic page set.
            first = repository.get_run_events(
                run_id, after_sequence=current, limit=2
            )
            self.assertEqual(len(first["events"]), 2)
            self.assertTrue(first["pagination"]["has_more"])
            self.assertEqual(
                [event["sequence_number"] for event in first["events"]],
                sorted(event["sequence_number"] for event in first["events"]),
            )
            self.assertEqual(first["events"][0]["event_id"], str(event_ids[0]))
            self.assertEqual(first["events"][0]["producer"], {
                "producer_type": "browser_automation",
                "producer_name": "browser_automation",
                "producer_version": "public-v1",
            })
            self.assertEqual(first["events"][0]["payload"], {
                "retrieval_status": "retrieved",
                "http_status": 200,
                "content_type": "application/json",
            })
            self.assertEqual(first["events"][0]["artifact_refs"], [])
            self.assertEqual(first["events"][0]["metadata"], {})

            second = repository.get_run_events(
                run_id,
                after_sequence=first["pagination"]["last_sequence_number"],
                limit=2,
            )
            self.assertEqual(len(second["events"]), 1)
            self.assertFalse(second["pagination"]["has_more"])
            self.assertEqual(second["events"][0]["event_id"], str(event_ids[2]))
            self.assertEqual(second["events"][0]["error"]["message"],
                             "A source retrieval operation failed.")
            self.assertNotIn(SENTINEL, str(first) + str(second))

            empty = repository.get_run_events(
                run_id,
                after_sequence=second["pagination"]["last_sequence_number"],
                limit=2,
            )
            self.assertEqual(empty["events"], [])
            self.assertEqual(
                empty["pagination"]["last_sequence_number"],
                second["pagination"]["last_sequence_number"],
            )
        finally:
            with psycopg.connect(database_url) as connection:
                for event_id in event_ids:
                    connection.execute(
                        "DELETE FROM private.oauth_investigation_events WHERE event_id = %s",
                        (event_id,),
                    )
                connection.execute(
                    "DELETE FROM private.oauth_investigation_events WHERE run_id = %s",
                    (run_id,),
                )
                connection.execute(
                    "DELETE FROM private.oauth_investigation_runs WHERE id = %s",
                    (run_id,),
                )
                connection.execute(
                    "DELETE FROM private.oauth_investigations WHERE id = %s",
                    (created["investigation_id"],),
                )


if __name__ == "__main__":
    unittest.main()
