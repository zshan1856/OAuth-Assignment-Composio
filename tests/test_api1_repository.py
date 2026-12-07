"""API 1 repository tests using a deterministic fake PostgreSQL connection."""

import json
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

from oauth_investigation_api.api1_models import InvestigationCreateRequest
from oauth_investigation_api.api1_repository import Api1Repository, canonical_request_hash
from oauth_investigation_api.errors import ApiError


class FakeCursor:
    def __init__(self, row=None):
        self.row = row

    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, insert_row=None, existing_row=None):
        self.insert_row = insert_row
        self.existing_row = existing_row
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
        if compact.startswith("INSERT INTO private.oauth_investigations"):
            return FakeCursor(self.insert_row)
        if compact.startswith("SELECT create_request_hash"):
            return FakeCursor(self.existing_row)
        if compact.startswith("SELECT event_id"):
            return FakeCursor(("event-id", 1, False))
        return FakeCursor(None)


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
        self.assertEqual(canonical_request_hash(self.body), canonical_request_hash(same))
        self.assertNotEqual(canonical_request_hash(self.body), canonical_request_hash(changed))

    def test_new_create_writes_investigation_run_and_created_event_in_one_transaction(self):
        connection = FakeConnection(insert_row=("investigation-id",))
        repository = Api1Repository(
            "postgresql://oauth_api:test@localhost/test",
            connect=Mock(return_value=connection),
        )
        response = repository.create_investigation(
            self.body, "key-new", package_version="0.1.0"
        )

        self.assertTrue(connection.entered)
        self.assertTrue(connection.exited)
        self.assertEqual(response["application_id"], None)
        self.assertEqual(response["investigation_status"], "queued")
        self.assertEqual(response["run_number"], 1)
        self.assertEqual(len(connection.calls), 3)
        self.assertIn("INSERT INTO private.oauth_investigation_runs", connection.calls[1][0])
        event_json = json.loads(connection.calls[2][1][0])
        self.assertEqual(event_json["event_type"], "investigation.created")
        self.assertEqual(event_json["payload"], {})
        self.assertEqual(len(event_json), 14)
        self.assertEqual(event_json["producer"]["producer_type"], "deterministic_service")
        self.assertEqual(event_json["sequence_number"], 0)

        investigation_params = connection.calls[0][1]
        self.assertEqual(investigation_params[1], "Notion")
        self.assertEqual(json.loads(investigation_params[3]), {
            "scenario_description": "Connect Notion to CRM"
        })
        self.assertEqual(json.loads(investigation_params[6]), response)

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
            existing_row=(canonical_request_hash(self.body), stored),
        )
        repository = Api1Repository(
            "postgresql://oauth_api:test@localhost/test",
            connect=Mock(return_value=connection),
        )
        response = repository.create_investigation(
            self.body, "key-replay", package_version="0.1.0"
        )
        self.assertEqual(response, stored)
        self.assertEqual(len(connection.calls), 2)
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
                self.body, "key-conflict", package_version="0.1.0"
            )
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.code, "idempotency_conflict")
        self.assertEqual(len(connection.calls), 2)

    def test_missing_conflict_row_is_internal_consistency_error(self):
        connection = FakeConnection(insert_row=None, existing_row=None)
        repository = Api1Repository(
            "postgresql://oauth_api:test@localhost/test",
            connect=Mock(return_value=connection),
        )
        with self.assertRaisesRegex(RuntimeError, "could not be reloaded"):
            repository.create_investigation(
                self.body, "key-race", package_version="0.1.0"
            )


if __name__ == "__main__":
    unittest.main()
