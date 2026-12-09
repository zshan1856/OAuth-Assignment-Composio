"""API 1 repository tests using a deterministic fake PostgreSQL connection."""

import json
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

import psycopg

from oauth_investigation_api.api1_models import InvestigationCreateRequest
from oauth_investigation_api.api1_repository import Api1Repository, canonical_request_hash
from oauth_investigation_api.errors import ApiError
from oauth_investigation_api.capabilities import token_hash


class FakeCursor:
    def __init__(self, row=None):
        self.row = row

    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, insert_row=None, existing_row=None, session_user="oauth_api"):
        self.insert_row = insert_row
        self.existing_row = existing_row
        self.session_user = session_user
        self.calls = []
        self.entered = False
        self.exited = False

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, exc_type, exc, tb):
        self.exited = True
        return False

    def execute(self, query, params=None):
        compact = " ".join(query.split())
        self.calls.append((compact, params))
        if compact == "SELECT session_user":
            return FakeCursor((self.session_user,))
        if compact.startswith("INSERT INTO private.oauth_investigations"):
            return FakeCursor(self.insert_row)
        if compact.startswith("SELECT create_request_hash"):
            return FakeCursor(self.existing_row)
        if compact.startswith("SELECT event_id"):
            return FakeCursor(("event-id", 1, False))
        return FakeCursor(None)


WORKSPACE_TOKEN = "A" * 43
WORKSPACE_HASH = token_hash(WORKSPACE_TOKEN)


class Api1RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.body = InvestigationCreateRequest(
            application_input="Notion",
            scenario_description="Connect Notion to CRM",
        )

    def test_canonical_hash_is_stable_and_sensitive_to_exact_input(self):
        same = InvestigationCreateRequest(
            application_input="Notion",
            scenario_description="Connect Notion to CRM",
        )
        changed = InvestigationCreateRequest(
            application_input=" Notion",
            scenario_description="Connect Notion to CRM",
        )
        self.assertEqual(canonical_request_hash(self.body, WORKSPACE_HASH), canonical_request_hash(same, WORKSPACE_HASH))
        self.assertNotEqual(canonical_request_hash(self.body, WORKSPACE_HASH), canonical_request_hash(changed, WORKSPACE_HASH))

    def test_new_create_writes_investigation_run_and_created_event_in_one_transaction(self):
        connection = FakeConnection(insert_row=("investigation-id",))
        connect = Mock(return_value=connection)
        repository = Api1Repository(
            "postgresql://oauth_api:test@localhost/test",
            connect=connect,
        )
        response = repository.create_investigation(
            self.body, "key-new", WORKSPACE_TOKEN, package_version="0.1.0"
        )
        self.assertEqual(
            connect.call_args.kwargs["options"],
            "-c lock_timeout=2000 -c statement_timeout=5000 -c transaction_timeout=10000",
        )
        self.assertEqual(connect.call_args.kwargs["connect_timeout"], 3)

        self.assertTrue(connection.entered)
        self.assertTrue(connection.exited)
        self.assertEqual(response["application_id"], None)
        self.assertEqual(response["investigation_status"], "queued")
        self.assertEqual(response["run_number"], 1)
        self.assertEqual(len(connection.calls), 6)
        self.assertIn("set_config('oauth.capability_hash'", connection.calls[0][0])
        self.assertEqual(connection.calls[1][0], "SELECT session_user")
        self.assertIn("oauth_api_reject_guide_token", connection.calls[2][0])
        self.assertIn("INSERT INTO private.oauth_investigation_runs", connection.calls[4][0])
        event_json = json.loads(connection.calls[5][1][0])
        self.assertEqual(event_json["event_type"], "investigation.created")
        self.assertEqual(event_json["payload"], {})
        self.assertEqual(len(event_json), 14)
        self.assertEqual(event_json["producer"]["producer_type"], "deterministic_service")
        self.assertEqual(event_json["sequence_number"], 1)

        investigation_params = connection.calls[3][1]
        self.assertEqual(investigation_params[1], "Notion")
        self.assertEqual(json.loads(investigation_params[3]), {
            "scenario_description": "Connect Notion to CRM"
        })
        self.assertEqual(json.loads(investigation_params[6]), response)
        self.assertEqual(investigation_params[7], WORKSPACE_HASH)
        self.assertEqual(len(investigation_params[8]), 32)

    def test_same_key_same_hash_replays_stored_response_without_new_run_or_event(self):
        stored = {
            "investigation_id": "stored-investigation",
            "application_id": None,
            "run_id": "stored-run",
            "trace_id": "stored-trace",
            "investigation_status": "queued",
            "run_number": 1,
            "created_at": "2026-12-01T10:00:00Z",
        }
        connection = FakeConnection(
            insert_row=None,
            existing_row=(canonical_request_hash(self.body, WORKSPACE_HASH), stored),
        )
        repository = Api1Repository(
            "postgresql://oauth_api:test@localhost/test",
            connect=Mock(return_value=connection),
        )
        response = repository.create_investigation(
            self.body, "key-replay", WORKSPACE_TOKEN, package_version="0.1.0"
        )
        self.assertEqual(response, stored)
        self.assertEqual(len(connection.calls), 5)
        self.assertNotIn("INSERT INTO private.oauth_investigation_runs", " ".join(
            call[0] for call in connection.calls
        ))

    def test_same_key_different_hash_returns_409(self):
        connection = FakeConnection(
            insert_row=None,
            existing_row=("different-hash", {}),
        )
        repository = Api1Repository(
            "postgresql://oauth_api:test@localhost/test",
            connect=Mock(return_value=connection),
        )
        with self.assertRaises(ApiError) as caught:
            repository.create_investigation(
                self.body, "key-conflict", WORKSPACE_TOKEN, package_version="0.1.0"
            )
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.code, "idempotency_conflict")
        self.assertEqual(len(connection.calls), 5)

    def test_conflict_row_hidden_by_rls_returns_idempotency_conflict(self):
        connection = FakeConnection(insert_row=None, existing_row=None)
        repository = Api1Repository(
            "postgresql://oauth_api:test@localhost/test",
            connect=Mock(return_value=connection),
        )
        with self.assertRaises(ApiError) as caught:
            repository.create_investigation(
                self.body, "key-race", WORKSPACE_TOKEN, package_version="0.1.0"
            )
        self.assertEqual(caught.exception.status_code, 409)

    def test_wrong_authenticated_database_role_fails_before_any_write(self):
        connection = FakeConnection(insert_row=("must-not-be-used",), session_user="postgres")
        repository = Api1Repository(
            "postgresql://unexpected-privileged-login/test",
            connect=Mock(return_value=connection),
        )
        with self.assertRaisesRegex(psycopg.OperationalError, "authenticate as oauth_api"):
            repository.create_investigation(
                self.body, "key-wrong-role", WORKSPACE_TOKEN, package_version="0.1.0"
            )
        self.assertEqual(len(connection.calls), 2)
        self.assertEqual(connection.calls[1][0], "SELECT session_user")


if __name__ == "__main__":
    unittest.main()
