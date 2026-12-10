"""API 4 repository integration against disposable PostgreSQL 17."""

import os
import unittest
from uuid import UUID, uuid4

import psycopg

from oauth_investigation_api.api1_models import InvestigationCreateRequest
from oauth_investigation_api.api1_repository import Api1Repository
from oauth_investigation_api.capabilities import token_hash
from oauth_investigation_api.api4_repository import Api4Repository


@unittest.skipUnless(os.environ.get("PGHOST"), "Disposable PostgreSQL CI service is not configured")
class Api4RepositoryPostgresTests(unittest.TestCase):
    def test_latest_run_and_ordered_stage_progress_use_api_role(self):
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

        repository = Api1Repository(database_url, connect=connect_as_api)
        created = repository.create_investigation(
            InvestigationCreateRequest(
                application_name=f"Synthetic API 4 fixture {uuid4()}",
                official_website_url="https://synthetic.example/",
            ),
            f"ci-api4-{uuid4()}",
            "A" * 43,
            package_version="0.1.0",
        )
        investigation_id = created["investigation_id"]
        run_id = created["run_id"]

        try:
            # Fixture writes use the disposable database owner, never oauth_api.
            with psycopg.connect(database_url) as connection:
                connection.execute(
                    """
                    INSERT INTO private.oauth_investigation_stage_runs (
                        run_id, stage_name, attempt_number, status,
                        input_json, started_at, completed_at, updated_at
                    )
                    VALUES
                        (%s, 'application_resolution', 1, 'completed',
                         '{}'::jsonb, clock_timestamp() - interval '2 seconds',
                         clock_timestamp() - interval '1 second', clock_timestamp()),
                        (%s, 'documentation_discovery', 1, NULL,
                         '{}'::jsonb, clock_timestamp(), NULL, clock_timestamp())
                    """,
                    (run_id, run_id),
                )

            result = Api4Repository(
                database_url,
                connect=connect_as_api,
                capability_hash=token_hash("A" * 43),
            ).get_latest_run(UUID(investigation_id))

            self.assertEqual(result["investigation_id"], investigation_id)
            self.assertEqual(result["latest_run"]["run_id"], run_id)
            self.assertEqual(result["latest_run"]["run_number"], 1)
            self.assertEqual(result["latest_run"]["current_stage"], "documentation_discovery")
            self.assertEqual(
                [item["stage_name"] for item in result["stage_progress"]],
                ["application_resolution", "documentation_discovery"],
            )
            self.assertEqual(result["stage_progress"][0]["status"], "completed")
            self.assertIsNone(result["stage_progress"][1]["status"])
        finally:
            with psycopg.connect(database_url) as connection:
                connection.execute(
                    """
                    DELETE FROM private.oauth_investigation_stage_runs
                    WHERE run_id = %s
                    """,
                    (run_id,),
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
                    (investigation_id,),
                )


if __name__ == "__main__":
    unittest.main()
