"""API 3 repository integration against disposable PostgreSQL 17."""

import os
import unittest
from uuid import UUID, uuid4

import psycopg

from oauth_investigation_api.api1_models import InvestigationCreateRequest
from oauth_investigation_api.api1_repository import Api1Repository
from oauth_investigation_api.capabilities import token_hash
from oauth_investigation_api.api3_repository import Api3Repository


@unittest.skipUnless(os.environ.get("PGHOST"), "Disposable PostgreSQL CI service is not configured")
class Api3RepositoryPostgresTests(unittest.TestCase):
    def test_detail_projects_application_stage_reviews_and_guide_safely(self):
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
            InvestigationCreateRequest(
                application_name=f"Synthetic API 3 fixture {uuid4()}",
                official_website_url="https://synthetic.example/",
            ),
            f"ci-api3-{uuid4()}",
            "A" * 43,
            package_version="0.1.0",
        )
        investigation_id = created["investigation_id"]
        run_id = created["run_id"]
        app_id = uuid4()
        review_id = str(uuid4())
        guide_id = uuid4()

        try:
            with psycopg.connect(database_url) as connection:
                connection.execute(
                    """
                    INSERT INTO private.oauth_applications (
                        id, canonical_name, normalized_name, identity_key,
                        canonical_domain, website_url, developer_url,
                        composio_toolkit_slug
                    )
                    VALUES (%s, 'CI API 3 App', 'ci api 3 app', %s,
                            'ci-api3.example.test', 'https://ci-api3.example.test',
                            'https://developers.ci-api3.example.test', 'ci_api3_app')
                    """,
                    (app_id, f"ci-api3:{app_id}"),
                )
                connection.execute(
                    """
                    UPDATE private.oauth_investigations
                    SET application_id = %s
                    WHERE id = %s
                    """,
                    (app_id, investigation_id),
                )
                connection.execute(
                    """
                    UPDATE private.oauth_investigation_runs
                    SET status = 'needs_review',
                        metadata = jsonb_build_object(
                            'review_state', jsonb_build_object(
                                'reviews', jsonb_build_array(
                                    jsonb_build_object(
                                        'review_id', (%s)::text,
                                        'review_type', 'scenario_clarification',
                                        'status', 'pending',
                                        'title', 'Confirm scenario',
                                        'prompt', 'Choose a scenario.',
                                        'context', jsonb_build_object(
                                            'reason_code', 'missing_information',
                                            'requested_action', 'Choose one',
                                            'blocking_scope', 'investigation',
                                            'can_continue_without_resolution', false
                                        ),
                                        'required_input', jsonb_build_object('inputs', jsonb_build_array()),
                                        'created_at', clock_timestamp()
                                    )
                                )
                            )
                        )
                    WHERE id = %s
                    """,
                    (review_id, run_id),
                )
                connection.execute(
                    """
                    INSERT INTO private.oauth_investigation_stage_runs (
                        run_id, stage_name, attempt_number, status,
                        input_json, review_state, started_at
                    )
                    VALUES (
                        %s, 'application_resolution', 1, NULL, '{}'::jsonb,
                        jsonb_build_object(
                            'reviews', jsonb_build_array(
                                jsonb_build_object(
                                    'review_id', (%s)::text,
                                    'review_type', 'application_identity',
                                    'status', 'pending',
                                    'title', 'Confirm identity',
                                    'prompt', 'Confirm the app identity.',
                                    'context', jsonb_build_object(
                                        'reason_code', 'ambiguous_identity',
                                        'requested_action', 'Confirm app',
                                        'blocking_scope', 'stage',
                                        'can_continue_without_resolution', false
                                    ),
                                    'required_input', jsonb_build_object('inputs', jsonb_build_array()),
                                    'created_at', clock_timestamp()
                                )
                            )
                        ),
                        clock_timestamp()
                    )
                    """,
                    (run_id, str(uuid4())),
                )
                connection.execute(
                    """
                    INSERT INTO private.oauth_guide_versions (
                        id, investigation_id, source_run_id, version_number,
                        schema_version, guide_json, readiness_score,
                        readiness_breakdown, content_hash
                    )
                    VALUES (
                        %s, %s, %s, 1, '1.0',
                        '{"schema_version":"1.0","metadata":{}}'::jsonb,
                        80, '{"checks":3}'::jsonb, repeat('b', 64)
                    )
                    """,
                    (guide_id, investigation_id, run_id),
                )

            result = Api3Repository(
                database_url,
                connect=connect_as_api,
                capability_hash=token_hash("A" * 43),
            ).get_investigation(UUID(investigation_id))

            self.assertEqual(result["investigation_id"], investigation_id)
            self.assertEqual(result["application"]["canonical_name"], "CI API 3 App")
            self.assertEqual(result["investigation_status"], "needs_review")
            self.assertEqual(result["latest_run"]["current_stage"], "application_resolution")
            self.assertEqual(
                [stage["stage_name"] for stage in result["stage_progress"]],
                ["application_resolution"],
            )
            self.assertEqual(len(result["pending_reviews"]), 2)
            self.assertEqual(result["pending_reviews"][0]["reason_code"], "missing_information")
            self.assertEqual(result["pending_reviews"][0]["description"], "Choose a scenario.")
            self.assertEqual(result["pending_reviews"][0]["blocking_scope"], "investigation")
            self.assertEqual(result["published_guide"]["guide_version_id"], str(guide_id))
        finally:
            with psycopg.connect(database_url) as connection:
                connection.execute(
                    "DELETE FROM private.oauth_guide_versions WHERE id = %s",
                    (guide_id,),
                )
                connection.execute(
                    "DELETE FROM private.oauth_investigation_stage_runs WHERE run_id = %s",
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
                connection.execute(
                    "DELETE FROM private.oauth_applications WHERE id = %s",
                    (app_id,),
                )


if __name__ == "__main__":
    unittest.main()
