from __future__ import annotations

from contextlib import contextmanager
import json
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
from uuid import uuid4
import unittest

from oauth_investigation_api.worker.guide_composition import (
    GuideCompositionError,
    persist_stage7_draft,
)
from oauth_investigation_api.worker.guide_composition_stage import (
    GuideCompositionStage,
    INPUT_CONTRACT,
    OUTPUT_CONTRACT,
)
from oauth_investigation_api.worker.lease import WorkerLease, WorkerLeaseRepository
from oauth_investigation_api.worker.openai_structured_composer import (
    OpenAIStructuredGenerationError,
)
from test_guide_composition import draft, snapshot_for_run
from test_guide_composition_models import SCHEMA_PATH, example_from_schema


def valid_guide(run_id):
    guide = example_from_schema(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))
    guide["metadata"]["investigation_run_id"] = str(run_id)
    return guide


def snapshot_for(current_lease):
    return snapshot_for_run(current_lease.run_id, current_lease.investigation_id)


def lease() -> WorkerLease:
    return WorkerLease(
        run_id=uuid4(),
        investigation_id=uuid4(),
        run_number=1,
        execution_mode="initial",
        lease_generation=1,
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        lease_capability="a" * 64,
    )


class FakeCursor:
    def __init__(self, row=None, rowcount=1):
        self.row = row
        self.rowcount = rowcount

    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, latest=None, started_event=None):
        self.latest = latest
        self.started_event = started_event or (uuid4(), uuid4())
        self.inserted_stage_id = uuid4()
        self.queries = []

    def execute(self, query, params=()):
        normalized = " ".join(query.split())
        self.queries.append((normalized, params))
        if "SELECT id,attempt_number,status,output_json" in normalized:
            return FakeCursor(self.latest)
        if "SELECT event_id,trace_id" in normalized:
            return FakeCursor(self.started_event)
        if "SELECT trace_id" in normalized:
            return FakeCursor((uuid4(),))
        if "INSERT INTO private.oauth_investigation_stage_runs" in normalized:
            return FakeCursor((self.inserted_stage_id,))
        if "SELECT id,status FROM private.oauth_investigation_stage_runs" in normalized:
            return FakeCursor((params[0], None))
        return FakeCursor(rowcount=1)


class FakeRepository(WorkerLeaseRepository):
    def __init__(self, connection):
        self.connection = connection

    @contextmanager
    def fenced_transaction(self, _lease):
        yield self.connection


class GuideCompositionStageTests(unittest.IsolatedAsyncioTestCase):
    async def test_composes_and_persists_only_after_snapshot_validation(self):
        current_lease = lease()
        current_snapshot = snapshot_for(current_lease)
        repository = FakeRepository(FakeConnection())
        persisted = {}

        async def composer(_context, _schema):
            return draft()

        def persist(*args, **kwargs):
            persisted.update(kwargs)

        with (
            patch(
                "oauth_investigation_api.worker.guide_composition_stage._append_event",
                return_value=(uuid4(), 1, False),
            ),
            patch(
                "oauth_investigation_api.worker.guide_composition_stage.load_guide_composition_input",
                return_value=current_snapshot,
            ),
            patch(
                "oauth_investigation_api.worker.guide_composition_stage.persist_stage7_draft",
                side_effect=persist,
            ),
        ):
            result = await GuideCompositionStage(
                repository, composer=composer
            ).execute(current_lease)

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.detail["contract_version"], OUTPUT_CONTRACT)
        self.assertIn("stage_run_id", persisted)
        self.assertEqual(
            persisted["output"]["composition_status"], "completed"
        )
        input_insert = next(
            params for query, params in repository.connection.queries
            if "INSERT INTO private.oauth_investigation_stage_runs" in query
        )
        self.assertIn("input_snapshot_sha256", input_insert[3])

    async def test_completed_stage_is_recomposed_when_upstream_snapshot_changes(self):
        current_lease = lease()
        current_snapshot = snapshot_for(current_lease)
        existing_guide = valid_guide(current_lease.run_id)
        existing = {
            "contract_version": OUTPUT_CONTRACT,
            "composition_status": "completed",
            "generation": {
                "provider": "test_provider",
                "model": "test_model",
                "structured_output": "composer_only_schema",
                "schema_version": "oauth-guide-1.0",
            },
            "guide_json": existing_guide,
        }
        stale_input = {
            "contract_version": INPUT_CONTRACT,
            "upstream_stages": [],
            "input_snapshot_sha256": "0" * 64,
        }
        connection = FakeConnection(
            latest=(uuid4(), 1, "completed", existing, datetime.now(timezone.utc), stale_input)
        )
        repository = FakeRepository(connection)
        stage = GuideCompositionStage(repository, composer=lambda _context, _schema: None)

        with patch(
            "oauth_investigation_api.worker.guide_composition_stage._append_event",
            return_value=(uuid4(), 1, False),
        ):
            attempt = stage._begin_stage(current_lease, current_snapshot)

        self.assertNotIn("existing_output", attempt)
        self.assertEqual(attempt["attempt_number"], 2)
        self.assertEqual(attempt["stage_run_id"], connection.inserted_stage_id)

    async def test_resumes_active_stage_attempt_without_creating_another(self):
        current_lease = lease()
        stage_run_id = uuid4()
        started_event_id = uuid4()
        trace_id = uuid4()
        started_at = datetime.now(timezone.utc)
        repository = FakeRepository(
            FakeConnection(
                latest=(
                    stage_run_id, 2, None, None, started_at,
                    {"contract_version": INPUT_CONTRACT, "upstream_stages": []},
                ),
                started_event=(started_event_id, trace_id),
            )
        )
        stage = GuideCompositionStage(
            repository,
            composer=lambda _context, _schema: None,
        )

        with patch(
            "oauth_investigation_api.worker.guide_composition_stage._append_event"
        ) as append_event:
            attempt = stage._begin_stage(current_lease)

        append_event.assert_not_called()
        self.assertEqual(attempt["stage_run_id"], stage_run_id)
        self.assertEqual(attempt["attempt_number"], 2)
        self.assertEqual(attempt["started_event_id"], started_event_id)
        self.assertEqual(attempt["trace_id"], trace_id)
        self.assertEqual(attempt["started_at"], started_at)

    async def test_resumed_attempt_blocks_if_upstream_snapshot_changed(self):
        current_lease = lease()
        stage_run_id = uuid4()
        started_event_id = uuid4()
        trace_id = uuid4()
        started_at = datetime.now(timezone.utc)
        active_input = {
            "contract_version": INPUT_CONTRACT,
            "upstream_stages": [{
                "stage_name": "application_resolution",
                "stage_run_id": str(uuid4()),
                "attempt_number": 1,
                "status": "completed",
            }],
        }
        repository = FakeRepository(
            FakeConnection(
                latest=(stage_run_id, 2, None, None, started_at, active_input),
                started_event=(started_event_id, trace_id),
            )
        )
        stage = GuideCompositionStage(
            repository,
            composer=lambda _context, _schema: None,
        )

        with (
            patch(
                "oauth_investigation_api.worker.guide_composition_stage.load_guide_composition_input",
                return_value=snapshot_for(current_lease),
            ),
            patch.object(stage, "_persist_terminal") as persist_terminal,
        ):
            result = await stage.execute(current_lease)

        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.reason, "upstream_snapshot_changed")
        self.assertEqual(persist_terminal.call_args.args[6], "blocked")

    async def test_reuses_a_previously_completed_stage_without_regeneration(self):
        current_lease = lease()
        current_snapshot = snapshot_for(current_lease)
        existing_guide = valid_guide(current_lease.run_id)
        existing = {
            "contract_version": OUTPUT_CONTRACT,
            "composition_status": "completed",
            "generation": {
                "provider": "test_provider",
                "model": "test_model",
                "structured_output": "composer_only_schema",
                "schema_version": "oauth-guide-1.0",
            },
            "guide_json": existing_guide,
        }
        existing_input = {
            "contract_version": INPUT_CONTRACT,
            "upstream_stages": GuideCompositionStage._upstream_stage_refs(current_snapshot),
            "input_snapshot_sha256": GuideCompositionStage._snapshot_fingerprint(current_snapshot),
        }
        repository = FakeRepository(
            FakeConnection(
                latest=(uuid4(), 1, "completed", existing, datetime.now(timezone.utc), existing_input)
            )
        )

        async def composer(_context, _schema):
            raise AssertionError("A completed guide must not be regenerated.")

        with patch(
            "oauth_investigation_api.worker.guide_composition_stage.load_guide_composition_input",
            return_value=current_snapshot,
        ) as loader:
            result = await GuideCompositionStage(
                repository, composer=composer
            ).execute(current_lease)

        loader.assert_called_once()
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "already_completed")
        self.assertEqual(
            result.detail["guide_json"]["metadata"]["investigation_run_id"],
            str(current_lease.run_id),
        )

    async def test_invalid_upstream_snapshot_blocks_stage(self):
        repository = FakeRepository(FakeConnection())
        stage = GuideCompositionStage(repository, composer=lambda _context, _schema: None)

        with (
            patch(
                "oauth_investigation_api.worker.guide_composition_stage._append_event",
                return_value=(uuid4(), 1, False),
            ),
            patch(
                "oauth_investigation_api.worker.guide_composition_stage.load_guide_composition_input",
                side_effect=GuideCompositionError("upstream_stage_missing"),
            ),
            patch.object(stage, "_persist_terminal") as persist_terminal,
        ):
            result = await stage.execute(lease())

        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.reason, "upstream_stage_missing")
        self.assertEqual(persist_terminal.call_args.args[6], "blocked")

    async def test_persistence_validation_failure_is_recorded_as_terminal_failure(self):
        current_lease = lease()
        repository = FakeRepository(FakeConnection())
        stage = GuideCompositionStage(
            repository,
            composer=lambda _context, _schema: None,
        )

        async def composer(_context, _schema):
            return draft()

        stage.composer = composer
        with (
            patch(
                "oauth_investigation_api.worker.guide_composition_stage._append_event",
                return_value=(uuid4(), 1, False),
            ),
            patch(
                "oauth_investigation_api.worker.guide_composition_stage.load_guide_composition_input",
                return_value=snapshot_for(current_lease),
            ),
            patch(
                "oauth_investigation_api.worker.guide_composition_stage.persist_stage7_draft",
                side_effect=GuideCompositionError("guide_document_too_large"),
            ),
            patch.object(stage, "_persist_terminal") as persist_terminal,
        ):
            result = await stage.execute(current_lease)

        self.assertEqual(result.status, "failed")
        self.assertEqual(result.reason, "guide_document_too_large")
        self.assertEqual(persist_terminal.call_args.args[6], "failed")
        self.assertEqual(persist_terminal.call_args.args[7], "guide_document_too_large")

    async def test_provider_rejection_diagnostics_are_forwarded_to_persistence(self):
        current_lease = lease()
        repository = FakeRepository(FakeConnection())
        stage = GuideCompositionStage(
            repository,
            composer=lambda _context, _schema: None,
        )

        async def failing_composer(_context, _schema):
            raise OpenAIStructuredGenerationError(
                "provider_request_rejected",
                http_status=400,
                details={
                    "model": "test-model",
                    "provider_error_type": "invalid_request_error",
                    "provider_error_code": "unsupported_value",
                    "provider_error_param": "text.format.schema",
                },
            )

        stage.composer = failing_composer
        with (
            patch(
                "oauth_investigation_api.worker.guide_composition_stage._append_event",
                return_value=(uuid4(), 1, False),
            ),
            patch(
                "oauth_investigation_api.worker.guide_composition_stage.load_guide_composition_input",
                return_value=snapshot_for(current_lease),
            ),
            patch.object(stage, "_persist_terminal") as persist_terminal,
        ):
            result = await stage.execute(current_lease)

        self.assertEqual(result.status, "failed")
        self.assertEqual(result.reason, "provider_request_rejected")
        self.assertEqual(persist_terminal.call_args.kwargs["http_status"], 400)
        self.assertEqual(
            persist_terminal.call_args.kwargs["error_details"]["provider_error_code"],
            "unsupported_value",
        )

    async def test_provider_timeout_is_recorded_as_retryable_failure(self):
        current_lease = lease()
        repository = FakeRepository(FakeConnection())
        stage = GuideCompositionStage(
            repository,
            composer=lambda _context, _schema: None,
        )

        async def failing_composer(_context, _schema):
            raise OpenAIStructuredGenerationError("provider_timeout")

        stage.composer = failing_composer
        with (
            patch(
                "oauth_investigation_api.worker.guide_composition_stage._append_event",
                return_value=(uuid4(), 1, False),
            ),
            patch(
                "oauth_investigation_api.worker.guide_composition_stage.load_guide_composition_input",
                return_value=snapshot_for(current_lease),
            ),
            patch.object(stage, "_persist_terminal") as persist_terminal,
        ):
            result = await stage.execute(current_lease)

        self.assertEqual(result.status, "failed")
        self.assertEqual(result.reason, "provider_timeout")
        self.assertEqual(persist_terminal.call_args.args[6], "failed")
        self.assertTrue(persist_terminal.call_args.args[8])


class Stage7PersistenceTests(unittest.TestCase):
    def test_successful_persistence_sets_terminal_stage_fields(self):
        stage_run_id = uuid4()
        connection = FakeConnection()
        repository = FakeRepository(connection)
        current_lease = lease()
        started_at = datetime.now(timezone.utc)
        persisted_guide = valid_guide(current_lease.run_id)
        output = {
            "contract_version": OUTPUT_CONTRACT,
            "composition_status": "completed",
            "generation": {
                "provider": "test_provider",
                "model": "test_model",
                "structured_output": "composer_only_schema",
                "schema_version": "oauth-guide-1.0",
            },
            "guide_json": persisted_guide,
        }

        with patch(
            "oauth_investigation_api.worker.guide_composition._append_event",
            return_value=(uuid4(), 1, False),
        ):
            persist_stage7_draft(
                repository,
                current_lease,
                stage_run_id=stage_run_id,
                trace_id=uuid4(),
                started_event_id=uuid4(),
                attempt_number=1,
                started_at=started_at,
                output=output,
            )

        update = next(
            (query, params) for query, params in connection.queries
            if "UPDATE private.oauth_investigation_stage_runs" in query
        )
        self.assertIn("SET output_json=%s::jsonb", update[0])
        self.assertNotIn("status=", update[0])
        self.assertNotIn("completed_at", update[0])
        self.assertEqual(update[1][1], stage_run_id)
        self.assertEqual(update[1][2], current_lease.run_id)


if __name__ == "__main__":
    unittest.main()
