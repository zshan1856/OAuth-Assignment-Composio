"""API 2 repository integration against disposable PostgreSQL 17."""

import os
import unittest
from datetime import datetime, timezone
from uuid import UUID, uuid4

import psycopg

from oauth_investigation_api.api1_models import InvestigationCreateRequest
from oauth_investigation_api.api1_repository import Api1Repository
from oauth_investigation_api.capabilities import token_hash
from oauth_investigation_api.api2_repository import Api2Repository


CURSOR_KEY = b"ci-only-api2-cursor-signing-key-32-bytes"


@unittest.skipUnless(os.environ.get("PGHOST"), "Disposable PostgreSQL CI service is not configured")
class Api2RepositoryPostgresTests(unittest.TestCase):
    def test_filters_literal_search_and_keyset_pagination(self):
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

        fixtures = []
        application_id = uuid4()
        guide_ids = []
        try:
            with psycopg.connect(database_url) as connection:
                connection.execute(
                    """
                    INSERT INTO private.oauth_applications (
                        id, canonical_name, normalized_name, identity_key,
                        canonical_domain, website_url, developer_url,
                        composio_toolkit_slug
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        application_id,
                        "Acme_100% OAuth",
                        "acme_100% oauth",
                        f"ci-api2:{application_id}",
                        "acme-100.example.test",
                        "https://acme-100.example.test",
                        "https://developers.acme-100.example.test",
                        "acme_100",
                    ),
                )

            for submitted in ("Acme_100% API2", "AcmeX100x API2", "Other API2"):
                created = Api1Repository(
                    database_url,
                    connect=connect_as_api,
                ).create_investigation(
                    InvestigationCreateRequest(application_name=submitted, official_website_url="https://synthetic.example/"),
                    f"ci-api2-{uuid4()}",
                    "A" * 43,
                    package_version="0.1.0",
                )
                fixtures.append((created["investigation_id"], created["run_id"]))

            with psycopg.connect(database_url) as connection:
                for index, (investigation_id, run_id) in enumerate(fixtures):
                    connection.execute(
                        """
                        UPDATE private.oauth_investigations
                        SET application_id = %s,
                            created_at = %s
                        WHERE id = %s
                        """,
                        (
                            application_id if index == 0 else None,
                            datetime(2026, 12, 8, 12, index, tzinfo=timezone.utc),
                            investigation_id,
                        ),
                    )
                    connection.execute(
                        "UPDATE private.oauth_investigation_runs SET status = %s WHERE id = %s",
                        (("completed", "failed", "queued")[index], run_id),
                    )

                guide_id = uuid4()
                guide_ids.append(guide_id)
                connection.execute(
                    """
                    INSERT INTO private.oauth_guide_versions (
                        id, investigation_id, source_run_id, version_number,
                        schema_version, guide_json, readiness_score,
                        readiness_breakdown, content_hash, published_at
                    )
                    VALUES (
                        %s, %s, %s, 1, '1.0',
                        '{"schema_version":"1.0","metadata":{}}'::jsonb,
                        80, '{"checks":3}'::jsonb, repeat('c', 64),
                        '2026-12-08T12:05:00Z'::timestamptz
                    )
                    """,
                    (guide_id, fixtures[0][0], fixtures[0][1]),
                )

            repository = Api2Repository(
                database_url,
                cursor_signing_key=CURSOR_KEY,
                connect=connect_as_api,
                capability_hash=token_hash("A" * 43),
            )
            literal_search = repository.list_investigations(query="Acme_100%")
            self.assertEqual(
                [item["investigation_id"] for item in literal_search["items"]],
                [fixtures[0][0]],
            )
            self.assertEqual(
                literal_search["items"][0]["application"]["canonical_name"],
                "Acme_100% OAuth",
            )
            self.assertEqual(
                literal_search["items"][0]["published_guide"]["guide_version_id"],
                str(guide_id),
            )

            completed = repository.list_investigations(status="completed", query="API2")
            self.assertEqual(
                [item["investigation_id"] for item in completed["items"]],
                [fixtures[0][0]],
            )

            first_page = repository.list_investigations(limit=1, query="API2")
            self.assertEqual(len(first_page["items"]), 1)
            self.assertTrue(first_page["pagination"]["has_more"])
            self.assertIsNotNone(first_page["pagination"]["next_cursor"])

            second_page = repository.list_investigations(
                limit=1,
                query="API2",
                cursor=first_page["pagination"]["next_cursor"],
            )
            self.assertEqual(len(second_page["items"]), 1)
            self.assertTrue(second_page["pagination"]["has_more"])

            third_page = repository.list_investigations(
                limit=1,
                query="API2",
                cursor=second_page["pagination"]["next_cursor"],
            )
            self.assertEqual(len(third_page["items"]), 1)
            self.assertFalse(third_page["pagination"]["has_more"])
            self.assertIsNone(third_page["pagination"]["next_cursor"])

            paged_ids = [
                first_page["items"][0]["investigation_id"],
                second_page["items"][0]["investigation_id"],
                third_page["items"][0]["investigation_id"],
            ]
            self.assertEqual(set(paged_ids), {fixture[0] for fixture in fixtures})
            self.assertEqual(len(set(paged_ids)), 3)
        finally:
            with psycopg.connect(database_url) as connection:
                for guide_id in guide_ids:
                    connection.execute(
                        "DELETE FROM private.oauth_guide_versions WHERE id = %s",
                        (guide_id,),
                    )
                for investigation_id, run_id in fixtures:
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
                    (application_id,),
                )


if __name__ == "__main__":
    unittest.main()
