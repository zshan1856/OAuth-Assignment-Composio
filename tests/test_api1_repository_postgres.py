"""API 1 repository integration test against the disposable PostgreSQL CI service."""

import base64
import os
import unittest
from uuid import UUID, uuid4

import psycopg

from oauth_investigation_api.api1_models import InvestigationCreateRequest
from oauth_investigation_api.api1_repository import Api1Repository
from oauth_investigation_api.errors import ApiError
from oauth_investigation_api.capabilities import derive_guide_share_token, token_hash


@unittest.skipUnless(os.environ.get("PGHOST") and os.environ.get("OAUTH_CAPABILITY_MIGRATION") == "1", "Requires disposable PostgreSQL with Migration 007 applied")
class Api1RepositoryPostgresTests(unittest.TestCase):
    def test_api_role_atomic_create_event_and_exact_idempotent_replay(self):
        database_url = (
            f"postgresql://{os.environ.get('PGUSER', 'postgres')}:"
            f"{os.environ.get('PGPASSWORD', 'postgres')}@"
            f"{os.environ.get('PGHOST', 'localhost')}:"
            f"{os.environ.get('PGPORT', '5432')}/"
            f"{os.environ.get('PGDATABASE', 'oauth_validation')}"
        )
        idempotency_key = f"ci-api1-repository-{uuid4()}"
        workspace_token = "A" * 43
        body = InvestigationCreateRequest(
            application_name="Synthetic API 1 integration fixture",
            official_website_url="https://synthetic.example/",
            scenario_description="Disposable PostgreSQL repository test",
        )

        def connect_as_api(*args, **kwargs):
            connection = psycopg.connect(*args, **kwargs)
            connection.execute("SET SESSION AUTHORIZATION oauth_api")
            return connection

        repository = Api1Repository(database_url, connect=connect_as_api)
        investigation_id = None
        try:
            first = repository.create_investigation(
                body,
                idempotency_key,
                workspace_token,
                package_version="0.1.0",
            )
            investigation_id = first["investigation_id"]

            self.assertEqual(
                set(first),
                {
                    "investigation_id", "application_id", "run_id", "trace_id",
                    "investigation_status", "run_number", "created_at",
                },
            )
            self.assertIsNone(first["application_id"])
            self.assertEqual(first["investigation_status"], "queued")
            self.assertEqual(first["run_number"], 1)

            with psycopg.connect(database_url) as connection:
                persisted = connection.execute(
                    """
                    SELECT i.application_id, i.submitted_input, i.submitted_url,
                           i.scenario_input, i.create_response_json, i.workspace_token_hash,
                           i.guide_share_token_hash, r.status, r.execution_mode,
                           e.event_type, e.sequence_number
                    FROM private.oauth_investigations i
                    JOIN private.oauth_investigation_runs r
                      ON r.investigation_id = i.id
                    JOIN private.oauth_investigation_events e
                      ON e.run_id = r.id
                    WHERE i.id = %s
                    """,
                    (investigation_id,),
                ).fetchone()

            self.assertIsNone(persisted[0])
            self.assertEqual(persisted[1], body.application_name)
            self.assertEqual(persisted[2], "https://synthetic.example/")
            self.assertEqual(persisted[3]["scenario_description"], body.scenario_description)
            self.assertEqual(persisted[3]["submission_metadata"]["official_website_url_original"], body.official_website_url)
            self.assertEqual(persisted[4], first)
            self.assertEqual(persisted[5], token_hash(workspace_token))
            self.assertEqual(len(persisted[6]), 32)
            self.assertEqual(persisted[7:11], ("queued", "initial", "investigation.created", 1))

            replay = repository.create_investigation(
                body,
                idempotency_key,
                workspace_token,
                package_version="0.1.0",
            )
            self.assertEqual(replay, first)

            changed = InvestigationCreateRequest(
                application_name="A different synthetic application",
                official_website_url="https://synthetic.example/",
                scenario_description="Disposable PostgreSQL repository test",
            )
            with self.assertRaises(ApiError) as caught:
                repository.create_investigation(
                    changed,
                    idempotency_key,
                    workspace_token,
                    package_version="0.1.0",
                )
            self.assertEqual(caught.exception.status_code, 409)
            self.assertEqual(caught.exception.code, "idempotency_conflict")
        finally:
            if investigation_id is not None:
                with psycopg.connect(database_url) as connection:
                    connection.execute(
                        """
                        DELETE FROM private.oauth_investigation_events
                        WHERE run_id IN (
                            SELECT id FROM private.oauth_investigation_runs
                            WHERE investigation_id = %s
                        )
                        """,
                        (investigation_id,),
                    )
                    connection.execute(
                        "DELETE FROM private.oauth_investigation_runs WHERE investigation_id = %s",
                        (investigation_id,),
                    )
                    connection.execute(
                        "DELETE FROM private.oauth_investigations WHERE id = %s",
                        (investigation_id,),
                    )


    def test_idempotency_key_cannot_replay_across_workspace_capabilities(self):
        database_url = (
            f"postgresql://{os.environ.get('PGUSER', 'postgres')}:"
            f"{os.environ.get('PGPASSWORD', 'postgres')}@"
            f"{os.environ.get('PGHOST', 'localhost')}:"
            f"{os.environ.get('PGPORT', '5432')}/"
            f"{os.environ.get('PGDATABASE', 'oauth_validation')}"
        )
        workspace_a = "A" * 43
        workspace_b = base64.urlsafe_b64encode(bytes(range(1, 33))).rstrip(b"=").decode("ascii")
        idempotency_key = f"ci-api1-cross-workspace-idem-{uuid4()}"
        body = InvestigationCreateRequest(
            application_name=f"Cross-workspace idempotency fixture {uuid4()}",
            official_website_url="https://synthetic.example/",
        )

        def connect_as_api(*args, **kwargs):
            connection = psycopg.connect(*args, **kwargs)
            connection.execute("SET SESSION AUTHORIZATION oauth_api")
            return connection

        repository = Api1Repository(database_url, connect=connect_as_api)
        investigation_id = None
        try:
            created = repository.create_investigation(
                body, idempotency_key, workspace_a, package_version="0.1.0",
            )
            investigation_id = created["investigation_id"]

            with self.assertRaises(ApiError) as caught:
                repository.create_investigation(
                    body, idempotency_key, workspace_b, package_version="0.1.0",
                )
            self.assertEqual(caught.exception.status_code, 409)
            self.assertEqual(caught.exception.code, "idempotency_conflict")
        finally:
            if investigation_id is not None:
                with psycopg.connect(database_url) as connection:
                    connection.execute(
                        """
                        DELETE FROM private.oauth_investigation_events
                        WHERE run_id IN (
                            SELECT id FROM private.oauth_investigation_runs
                            WHERE investigation_id=%s
                        )
                        """,
                        (investigation_id,),
                    )
                    connection.execute(
                        "DELETE FROM private.oauth_investigation_runs WHERE investigation_id=%s",
                        (investigation_id,),
                    )
                    connection.execute(
                        "DELETE FROM private.oauth_investigations WHERE id=%s",
                        (investigation_id,),
                    )

    def test_workspace_and_guide_share_tokens_are_not_persisted_in_plaintext(self):
        database_url = (
            f"postgresql://{os.environ.get('PGUSER', 'postgres')}:"
            f"{os.environ.get('PGPASSWORD', 'postgres')}@"
            f"{os.environ.get('PGHOST', 'localhost')}:"
            f"{os.environ.get('PGPORT', '5432')}/"
            f"{os.environ.get('PGDATABASE', 'oauth_validation')}"
        )
        workspace_token = "A" * 43
        idempotency_key = f"ci-api1-token-storage-{uuid4()}"
        body = InvestigationCreateRequest(
            application_name=f"Token storage fixture {uuid4()}",
            official_website_url="https://synthetic.example/",
        )

        def connect_as_api(*args, **kwargs):
            connection = psycopg.connect(*args, **kwargs)
            connection.execute("SET SESSION AUTHORIZATION oauth_api")
            return connection

        repository = Api1Repository(database_url, connect=connect_as_api)
        investigation_id = None
        try:
            created = repository.create_investigation(
                body, idempotency_key, workspace_token, package_version="0.1.0",
            )
            investigation_id = created["investigation_id"]
            guide_token = derive_guide_share_token(workspace_token, UUID(investigation_id))

            with psycopg.connect(database_url) as connection:
                persisted = connection.execute(
                    """
                    SELECT
                      to_jsonb(i)::text,
                      COALESCE((
                        SELECT string_agg(to_jsonb(r)::text, ' ')
                        FROM private.oauth_investigation_runs r
                        WHERE r.investigation_id=i.id
                      ), ''),
                      COALESCE((
                        SELECT string_agg(to_jsonb(e)::text, ' ')
                        FROM private.oauth_investigation_events e
                        JOIN private.oauth_investigation_runs r ON r.id=e.run_id
                        WHERE r.investigation_id=i.id
                      ), '')
                    FROM private.oauth_investigations i
                    WHERE i.id=%s
                    """,
                    (investigation_id,),
                ).fetchone()

            serialized_records = " ".join(persisted)
            self.assertNotIn(workspace_token, serialized_records)
            self.assertNotIn(guide_token, serialized_records)
            self.assertNotIn("workspace_token", created)
            self.assertNotIn("guide_share_token", created)
        finally:
            if investigation_id is not None:
                with psycopg.connect(database_url) as connection:
                    connection.execute(
                        """
                        DELETE FROM private.oauth_investigation_events
                        WHERE run_id IN (
                            SELECT id FROM private.oauth_investigation_runs
                            WHERE investigation_id=%s
                        )
                        """,
                        (investigation_id,),
                    )
                    connection.execute(
                        "DELETE FROM private.oauth_investigation_runs WHERE investigation_id=%s",
                        (investigation_id,),
                    )
                    connection.execute(
                        "DELETE FROM private.oauth_investigations WHERE id=%s",
                        (investigation_id,),
                    )


if __name__ == "__main__":
    unittest.main()
