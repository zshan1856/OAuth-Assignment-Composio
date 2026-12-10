"""API 1 repository tests using a deterministic fake PostgreSQL connection."""
import json
import unittest
from unittest.mock import Mock
import psycopg
from oauth_investigation_api.api1_models import InvestigationCreateRequest
from oauth_investigation_api.api1_repository import Api1Repository, canonical_request_hash
from oauth_investigation_api.errors import ApiError
from oauth_investigation_api.capabilities import token_hash

class FakeCursor:
    def __init__(self, row=None): self.row = row
    def fetchone(self): return self.row

class FakeConnection:
    def __init__(self, insert_row=None, existing_row=None, session_user="oauth_api"):
        self.insert_row, self.existing_row, self.session_user = insert_row, existing_row, session_user
        self.calls, self.entered, self.exited = [], False, False
    def __enter__(self): self.entered=True; return self
    def __exit__(self, exc_type, exc, tb): self.exited=True; return False
    def execute(self, query, params=None):
        compact = " ".join(query.split())
        self.calls.append((compact, params))
        if compact == "SELECT session_user": return FakeCursor((self.session_user,))
        if compact.startswith("INSERT INTO private.oauth_investigations"): return FakeCursor(self.insert_row)
        if compact.startswith("SELECT create_request_hash"): return FakeCursor(self.existing_row)
        if compact.startswith("SELECT event_id"): return FakeCursor(("event-id", 1, False))
        return FakeCursor(None)

WORKSPACE_TOKEN = "A" * 43
WORKSPACE_HASH = token_hash(WORKSPACE_TOKEN)

class Api1RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.body = InvestigationCreateRequest(application_name="Notion", official_website_url="https://www.notion.so/", scenario_description="Connect Notion to CRM")

    def test_hash_is_stable_and_covers_name_url_scenario_and_workspace(self):
        same = InvestigationCreateRequest(application_name="Notion", official_website_url="https://www.notion.so/", scenario_description="Connect Notion to CRM")
        changed = InvestigationCreateRequest(application_name="Notion", official_website_url="https://notion.so/", scenario_description="Connect Notion to CRM")
        self.assertEqual(canonical_request_hash(self.body, WORKSPACE_HASH), canonical_request_hash(same, WORKSPACE_HASH))
        self.assertNotEqual(canonical_request_hash(self.body, WORKSPACE_HASH), canonical_request_hash(changed, WORKSPACE_HASH))

    def test_create_persists_name_normalized_url_and_original_url_provenance(self):
        connection = FakeConnection(insert_row=("investigation-id",))
        repository = Api1Repository("postgresql://oauth_api:test@localhost/test", connect=Mock(return_value=connection))
        response = repository.create_investigation(self.body, "key-new", WORKSPACE_TOKEN, package_version="0.1.0")
        self.assertTrue(connection.entered and connection.exited)
        self.assertIsNone(response["application_id"])
        self.assertEqual(len(connection.calls), 6)
        params = connection.calls[3][1]
        self.assertEqual(params[1], "Notion")
        self.assertEqual(params[2], "https://www.notion.so/")
        scenario = json.loads(params[3])
        self.assertEqual(scenario["scenario_description"], "Connect Notion to CRM")
        self.assertEqual(scenario["submission_metadata"]["official_website_url_original"], "https://www.notion.so/")
        self.assertEqual(json.loads(params[6]), response)
        self.assertEqual(params[7], WORKSPACE_HASH)
        self.assertEqual(len(params[8]), 32)
        self.assertIn("INSERT INTO private.oauth_investigation_runs", connection.calls[4][0])
        event = json.loads(connection.calls[5][1][0])
        self.assertEqual(event["event_type"], "investigation.created")

    def test_same_key_and_same_request_replays_exact_response(self):
        stored = {"investigation_id":"stored","application_id":None,"run_id":"run","trace_id":"trace","investigation_status":"queued","run_number":1,"created_at":"2026-12-01T10:00:00Z"}
        connection = FakeConnection(insert_row=None, existing_row=(canonical_request_hash(self.body, WORKSPACE_HASH), stored))
        repository = Api1Repository("postgresql://oauth_api:test@localhost/test", connect=Mock(return_value=connection))
        self.assertEqual(repository.create_investigation(self.body, "key-replay", WORKSPACE_TOKEN, package_version="0.1.0"), stored)
        self.assertEqual(len(connection.calls), 5)
        self.assertNotIn("INSERT INTO private.oauth_investigation_runs", " ".join(call[0] for call in connection.calls))

    def test_same_key_and_different_request_returns_409(self):
        connection = FakeConnection(insert_row=None, existing_row=("different-hash", {}))
        repository = Api1Repository("postgresql://oauth_api:test@localhost/test", connect=Mock(return_value=connection))
        with self.assertRaises(ApiError) as caught:
            repository.create_investigation(self.body, "key-conflict", WORKSPACE_TOKEN, package_version="0.1.0")
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.code, "idempotency_conflict")

    def test_hidden_conflicting_key_returns_same_conflict(self):
        connection = FakeConnection(insert_row=None, existing_row=None)
        repository = Api1Repository("postgresql://oauth_api:test@localhost/test", connect=Mock(return_value=connection))
        with self.assertRaises(ApiError) as caught:
            repository.create_investigation(self.body, "key-hidden", WORKSPACE_TOKEN, package_version="0.1.0")
        self.assertEqual(caught.exception.status_code, 409)

    def test_wrong_database_role_fails_before_writes(self):
        connection = FakeConnection(insert_row=("unused",), session_user="postgres")
        repository = Api1Repository("postgresql://wrong/test", connect=Mock(return_value=connection))
        with self.assertRaisesRegex(psycopg.OperationalError, "authenticate as oauth_api"):
            repository.create_investigation(self.body, "key-role", WORKSPACE_TOKEN, package_version="0.1.0")
        self.assertEqual(len(connection.calls), 2)

if __name__ == "__main__":
    unittest.main()
