"""Cross-workspace authorization integration for management APIs 2–5, 9 and 10."""

import base64
import os
import unittest
from uuid import UUID, uuid4

import psycopg

from oauth_investigation_api.api1_models import InvestigationCreateRequest
from oauth_investigation_api.api1_repository import Api1Repository
from oauth_investigation_api.api2_repository import Api2Repository
from oauth_investigation_api.api3_repository import Api3Repository, InvestigationNotFoundError as Api3NotFound
from oauth_investigation_api.api4_repository import Api4Repository, InvestigationNotFoundError as Api4NotFound
from oauth_investigation_api.api5_repository import Api5Repository, RunNotFoundError
from oauth_investigation_api.api9_models import ReviewResponseRequest
from oauth_investigation_api.api9_repository import Api9Repository, ReviewNotFoundError
from oauth_investigation_api.api10_repository import Api10Repository, InvestigationNotFoundError as Api10NotFound
from oauth_investigation_api.capabilities import derive_guide_share_token, token_hash
from oauth_investigation_api.errors import ApiError


@unittest.skipUnless(os.environ.get("PGHOST") and os.environ.get("OAUTH_CAPABILITY_MIGRATION") == "1",
                     "Requires disposable PostgreSQL with Migration 007 applied")
class CapabilityCrossWorkspacePostgresTests(unittest.TestCase):
    def setUp(self):
        self.database_url = (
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

        self.connect_as_api = connect_as_api
        self.workspace_a = "A" * 43
        self.workspace_b = base64.urlsafe_b64encode(bytes(range(1, 33))).rstrip(b"=").decode("ascii")
        self.created = []
        self.review_id = uuid4()

        for label, token in (("A", self.workspace_a), ("B", self.workspace_b)):
            item = Api1Repository(
                self.database_url, connect=self.connect_as_api
            ).create_investigation(
                InvestigationCreateRequest(
                    application_name=f"Cross-workspace {label} {uuid4()}",
                    official_website_url="https://synthetic.example/",
                ),
                f"ci-cross-workspace-{label}-{uuid4()}",
                token,
                package_version="0.1.0",
            )
            self.created.append((
                UUID(item["investigation_id"]),
                UUID(item["run_id"]),
            ))

        self.investigation_a, self.run_a = self.created[0]
        self.investigation_b, self.run_b = self.created[1]

        # Seed a real pending review on Workspace B. Workspace A must not be
        # able to discover or resolve it, even when it knows both identifiers.
        with psycopg.connect(self.database_url) as connection:
            connection.execute(
                """
                UPDATE private.oauth_investigation_runs
                SET status='needs_review',
                    metadata=jsonb_build_object(
                      'review_state', jsonb_build_object(
                        'reviews', jsonb_build_array(
                          jsonb_build_object(
                            'review_id', %s::text,
                            'review_type', 'scenario_clarification',
                            'status', 'pending',
                            'title', 'Confirm scenario',
                            'prompt', 'Choose a scenario.',
                            'required_input', jsonb_build_object('inputs', '[]'::jsonb),
                            'created_at', clock_timestamp()
                          )
                        )
                      )
                    )
                WHERE id=%s
                """,
                (str(self.review_id), self.run_b),
            )

    def tearDown(self):
        with psycopg.connect(self.database_url) as connection:
            for investigation_id, run_id in self.created:
                connection.execute(
                    "DELETE FROM private.oauth_investigation_stage_runs WHERE run_id=%s",
                    (run_id,),
                )
                connection.execute(
                    "DELETE FROM private.oauth_investigation_events WHERE run_id=%s",
                    (run_id,),
                )
                connection.execute(
                    "DELETE FROM private.oauth_investigation_runs WHERE id=%s",
                    (run_id,),
                )
                connection.execute(
                    "DELETE FROM private.oauth_investigations WHERE id=%s",
                    (investigation_id,),
                )

    def test_management_read_apis_cannot_cross_workspace_boundary(self):
        workspace_hash = token_hash(self.workspace_a)
        api2 = Api2Repository(
            self.database_url, cursor_signing_key=b"ci-only-api2-cursor-signing-key-32-bytes",
            connect=self.connect_as_api, capability_hash=workspace_hash,
        )
        listed = api2.list_investigations()
        listed_ids = {item["investigation_id"] for item in listed["items"]}
        self.assertIn(str(self.investigation_a), listed_ids)
        self.assertNotIn(str(self.investigation_b), listed_ids)

        # A valid guide-share bearer is not interchangeable with a workspace
        # bearer on a management endpoint; API 2 deliberately returns 404.
        guide_hash = token_hash(
            derive_guide_share_token(self.workspace_a, self.investigation_a)
        )
        guide_as_workspace = Api2Repository(
            self.database_url,
            cursor_signing_key=b"ci-only-api2-cursor-signing-key-32-bytes",
            connect=self.connect_as_api,
            capability_hash=guide_hash,
        )
        with self.assertRaises(ApiError) as denied:
            guide_as_workspace.list_investigations()
        self.assertEqual(denied.exception.status_code, 404)

        api3 = Api3Repository(
            self.database_url, connect=self.connect_as_api,
            capability_hash=workspace_hash,
        )
        with self.assertRaises(Api3NotFound):
            api3.get_investigation(self.investigation_b)

        api4 = Api4Repository(
            self.database_url, connect=self.connect_as_api,
            capability_hash=workspace_hash,
        )
        with self.assertRaises(Api4NotFound):
            api4.get_latest_run(self.investigation_b)

        api5 = Api5Repository(
            self.database_url, connect=self.connect_as_api,
            capability_hash=workspace_hash,
        )
        with self.assertRaises(RunNotFoundError):
            api5.get_run_events(self.run_b)

    def test_review_response_and_run_mutation_cannot_cross_workspace_boundary(self):
        workspace_hash = token_hash(self.workspace_a)
        api9 = Api9Repository(
            self.database_url, connect=self.connect_as_api,
            capability_hash=workspace_hash,
        )
        body = ReviewResponseRequest(action="dismiss", response=None)
        with self.assertRaises(ReviewNotFoundError):
            api9.respond_to_review(
                self.investigation_b, self.review_id, body,
                f"ci-cross-workspace-review-{uuid4()}",
            )

        api10 = Api10Repository(
            self.database_url, connect=self.connect_as_api,
            capability_hash=workspace_hash,
        )
        with self.assertRaises(Api10NotFound):
            api10.create_run(
                self.investigation_b, "retry",
                f"ci-cross-workspace-run-{uuid4()}",
            )


if __name__ == "__main__":
    unittest.main()
