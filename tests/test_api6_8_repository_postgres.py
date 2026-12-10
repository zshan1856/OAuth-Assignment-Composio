"""API 6–8 guide projections against the disposable PostgreSQL 17 database."""

import base64
import os
import secrets
import unittest
from uuid import UUID, uuid4

import psycopg
from psycopg import sql
from fastapi.testclient import TestClient
from unittest.mock import patch

from oauth_investigation_api.api1_models import InvestigationCreateRequest
from oauth_investigation_api.api1_repository import Api1Repository
from oauth_investigation_api.capabilities import derive_guide_share_token, token_hash
from oauth_investigation_api.api6_8_repository import Api6To8Repository, InvestigationNotFoundError
from oauth_investigation_api.app import create_app


GUIDE_V1 = {
    "schema_version": "1.0", "application": {"name": "Synthetic provider"},
    "scenario": {}, "managed_auth": {}, "overview": {}, "readiness": {"score": 70},
    "estimates": {}, "prerequisites": [], "oauth_configuration": {}, "setup_steps": [],
    "approval": {}, "blockers": [], "agent_vs_human": {}, "testing": {},
    "sources": [], "evidence_summary": {}, "limitations": [],
    "metadata": {"investigation_run_id": "fixture-run", "guide_version": 1},
}
GUIDE_V2 = {
    **GUIDE_V1, "readiness": {"score": 90},
    "metadata": {"investigation_run_id": "fixture-run", "guide_version": 2},
}
VALIDATION_REPORT = {
    "status": "passed", "summary": "Synthetic guide validation passed",
    "checks": [{"check": "schema", "status": "passed"}],
}


@unittest.skipUnless(os.environ.get("PGHOST"), "Disposable PostgreSQL CI service is not configured")
class Api6To8RepositoryPostgresTests(unittest.TestCase):
    def test_latest_history_and_exact_guide_version(self):
        database_url = (
            f"postgresql://{os.environ.get('PGUSER', 'postgres')}:"
            f"{os.environ.get('PGPASSWORD', 'postgres')}@"
            f"{os.environ.get('PGHOST', 'localhost')}:"
            f"{os.environ.get('PGPORT', '5432')}/"
            f"{os.environ.get('PGDATABASE', 'oauth_validation')}"
        )

        workspace_token = base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode("ascii")
        foreign_workspace_token = base64.urlsafe_b64encode(bytes(range(1, 33))).rstrip(b"=").decode("ascii")

        def connect_as_api(*args, **kwargs):
            connection = psycopg.connect(*args, **kwargs)
            connection.execute("SET SESSION AUTHORIZATION oauth_api")
            return connection

        created = Api1Repository(database_url, connect=connect_as_api).create_investigation(
            InvestigationCreateRequest(application_name=f"Synthetic API 6–8 fixture {uuid4()}", official_website_url="https://synthetic.example/"),
            f"ci-api6-8-{uuid4()}",
            workspace_token,
            package_version="0.1.0",
        )
        investigation_id = UUID(created["investigation_id"])
        run_id = UUID(created["run_id"])
        foreign_created = Api1Repository(database_url, connect=connect_as_api).create_investigation(
            InvestigationCreateRequest(application_name=f"Foreign synthetic API 6–8 fixture {uuid4()}", official_website_url="https://synthetic.example/"),
            f"ci-api6-8-foreign-{uuid4()}",
            foreign_workspace_token,
            package_version="0.1.0",
        )
        foreign_investigation_id = UUID(foreign_created["investigation_id"])
        foreign_run_id = UUID(foreign_created["run_id"])
        foreign_guide_id = uuid4()
        guide_ids = [uuid4(), uuid4()]
        try:
            with psycopg.connect(database_url) as connection:
                completed_at = connection.execute("SELECT clock_timestamp()").fetchone()[0]
                connection.execute(
                    """
                    INSERT INTO private.oauth_investigation_stage_runs (
                        run_id, stage_name, attempt_number, status, input_json,
                        output_json, started_at, completed_at, updated_at
                    )
                    VALUES (%s, 'guide_validation', 1, 'completed', '{}'::jsonb,
                            %s::jsonb, %s, %s, %s)
                    """,
                    (
                        run_id, psycopg.types.json.Jsonb(VALIDATION_REPORT),
                        completed_at, completed_at, completed_at,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO private.oauth_guide_versions (
                        id, investigation_id, source_run_id, version_number,
                        schema_version, guide_json, readiness_score,
                        readiness_breakdown, content_hash, published_at, metadata
                    )
                    VALUES (%s, %s, %s, 1, '1.0', %s::jsonb, 70,
                            %s::jsonb, %s, %s, '{}'::jsonb)
                    """,
                    (
                        foreign_guide_id, foreign_investigation_id, foreign_run_id,
                        psycopg.types.json.Jsonb(GUIDE_V1),
                        psycopg.types.json.Jsonb({"score": 70}), "c" * 64, completed_at,
                    ),
                )
                for version_number, guide_id, guide in (
                    (1, guide_ids[0], GUIDE_V1), (2, guide_ids[1], GUIDE_V2)
                ):
                    connection.execute(
                        """
                        INSERT INTO private.oauth_guide_versions (
                            id, investigation_id, source_run_id, version_number,
                            schema_version, guide_json, readiness_score,
                            readiness_breakdown, content_hash, published_at, metadata
                        )
                        VALUES (%s, %s, %s, %s, '1.0', %s::jsonb, %s,
                                %s::jsonb, %s, %s, '{}'::jsonb)
                        """,
                        (
                            guide_id, investigation_id, run_id, version_number,
                            psycopg.types.json.Jsonb(guide),
                            70 if version_number == 1 else 90,
                            psycopg.types.json.Jsonb({"score": 70 if version_number == 1 else 90}),
                            ("a" if version_number == 1 else "b") * 64, completed_at,
                        ),
                    )

            repository = Api6To8Repository(
                database_url, connect=connect_as_api,
                capability_hash=token_hash(
                    derive_guide_share_token(workspace_token, investigation_id)
                ),
            )
            latest = repository.get_latest_guide(investigation_id)
            self.assertEqual(latest["guide_version_id"], str(guide_ids[1]))
            self.assertEqual(latest["guide_status"], "published")
            self.assertEqual(latest["readiness_score"], 90)
            self.assertEqual(latest["validation_report"], VALIDATION_REPORT)
            self.assertIsNotNone(latest["validated_at"])
            self.assertEqual(latest["change_summary"], {
                "kind": "revision", "previous_version_number": 1,
                "changed_sections": ["readiness"],
            })
            self.assertNotIn("guide_json", latest)

            history = repository.list_guide_versions(investigation_id, limit=1, offset=0)
            self.assertEqual(history["pagination"], {
                "limit": 1, "offset": 0, "total": 2, "has_more": True,
            })
            self.assertEqual(history["versions"][0]["version_number"], 2)
            self.assertNotIn("guide_json", history["versions"][0])

            second_page = repository.list_guide_versions(investigation_id, limit=1, offset=1)
            self.assertFalse(second_page["pagination"]["has_more"])
            self.assertEqual(second_page["versions"][0]["version_number"], 1)
            self.assertEqual(
                second_page["versions"][0]["change_summary"]["changed_sections"],
                sorted(set(GUIDE_V1) - {"metadata"}),
            )
            self.assertEqual(second_page["versions"][0]["change_summary"]["kind"], "initial")

            exact = repository.get_guide_version(guide_ids[0])
            self.assertEqual(exact["guide_json"], GUIDE_V1)
            self.assertEqual(len(exact["guide_json"]), 18)
            self.assertEqual(exact["source_run_id"], str(run_id))

            # A workspace bearer is not accepted as a guide-share capability.
            workspace_as_guide = Api6To8Repository(
                database_url,
                connect=connect_as_api,
                capability_hash=token_hash(workspace_token),
            )
            with self.assertRaises(InvestigationNotFoundError):
                workspace_as_guide.get_latest_guide(investigation_id)

            # Exercise the actual HTTP routes, not only repository/RLS projections.
            # A share token for Workspace A must not reveal Workspace B's IDs.
            share_token = derive_guide_share_token(workspace_token, investigation_id)

            # Migration 003 deliberately creates oauth_api as LOGIN without a
            # password. The HTTP application opens its own connection from
            # DATABASE_URL, so SET SESSION AUTHORIZATION in connect_as_api
            # cannot configure this real route path. Provision a random,
            # test-only password in the disposable CI database and connect
            # the HTTP test as oauth_api, preserving the production role check.
            api_role_password = secrets.token_urlsafe(32)
            with psycopg.connect(database_url) as connection:
                connection.execute(
                    sql.SQL("ALTER ROLE oauth_api WITH PASSWORD {}").format(
                        sql.Literal(api_role_password)
                    )
                )
            api_database_url = psycopg.conninfo.make_conninfo(
                database_url, user="oauth_api", password=api_role_password
            )
            with patch.dict(
                os.environ, {"DATABASE_URL": api_database_url}, clear=True
            ):
                with TestClient(create_app()) as client:
                    headers = {"Authorization": f"Bearer {share_token}"}
                    foreign_paths = (
                        f"/api/v1/investigations/{foreign_investigation_id}/guide",
                        f"/api/v1/investigations/{foreign_investigation_id}/guide-versions",
                        f"/api/v1/guide-versions/{foreign_guide_id}",
                    )
                    for path in foreign_paths:
                        with self.subTest(foreign_path=path):
                            response = client.get(path, headers=headers)
                            self.assertEqual(response.status_code, 404)
                            self.assertEqual(set(response.json()["error"]), {
                                "code", "message", "details", "retryable", "request_id",
                            })
                            self.assertNotIn(str(foreign_investigation_id), response.text)
                            self.assertNotIn(str(foreign_guide_id), response.text)
        finally:
            with psycopg.connect(database_url) as connection:
                # Remove the temporary credential; the CI database is
                # disposable, but do not leave the role password configured.
                connection.execute("ALTER ROLE oauth_api WITH PASSWORD NULL")
                connection.execute(
                    "DELETE FROM private.oauth_guide_versions WHERE id = ANY(%s)",
                    (guide_ids,),
                )
                connection.execute(
                    "DELETE FROM private.oauth_guide_versions WHERE id = %s",
                    (foreign_guide_id,),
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
                    "DELETE FROM private.oauth_investigation_runs WHERE id = %s", (run_id,)
                )
                connection.execute(
                    "DELETE FROM private.oauth_investigations WHERE id = %s",
                    (investigation_id,),
                )
                connection.execute(
                    "DELETE FROM private.oauth_investigation_events WHERE run_id = %s",
                    (foreign_run_id,),
                )
                connection.execute(
                    "DELETE FROM private.oauth_investigation_runs WHERE id = %s",
                    (foreign_run_id,),
                )
                connection.execute(
                    "DELETE FROM private.oauth_investigations WHERE id = %s",
                    (foreign_investigation_id,),
                )


if __name__ == "__main__":
    unittest.main()
