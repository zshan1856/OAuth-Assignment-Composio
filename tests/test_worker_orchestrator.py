"""Tests for ordered nine-stage orchestration and the Stage 1 adapter."""
import asyncio
from datetime import datetime, timedelta, timezone
import unittest
from uuid import uuid4

from oauth_investigation_api.worker.application_resolution import ResolutionExecution
from oauth_investigation_api.worker.lease import WorkerLease
from oauth_investigation_api.worker.orchestrator import (
    ApplicationResolutionHandler,
    ManagedOAuthLookupHandler,
    InvestigationOrchestrator,
    PipelineNotReadyError,
    StageExecutionResult,
    StageHandlerContractError,
    STAGE_ORDER,
)


def make_lease():
    return WorkerLease(
        run_id=uuid4(),
        investigation_id=uuid4(),
        run_number=1,
        execution_mode="initial",
        lease_generation=1,
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        lease_capability="a" * 64,
    )


def completed_handlers(first):
    handlers = {"application_resolution": first}
    for stage_name in STAGE_ORDER[1:]:
        async def handler(_lease, name=stage_name):
            return StageExecutionResult(status="completed", detail=name)
        handlers[stage_name] = handler
    return handlers


class FakeApplicationResolutionStage:
    def __init__(self, result):
        self.result = result
        self.received = []

    async def execute(self, lease):
        self.received.append(lease)
        return self.result


class FakeManagedOAuthLookupStage:
    def __init__(self, result):
        self.result = result
        self.received = []

    async def execute(self, lease):
        self.received.append(lease)
        return self.result


class InvestigationOrchestratorTests(unittest.IsolatedAsyncioTestCase):
    async def test_incomplete_registry_fails_before_any_stage_runs(self):
        calls = []

        async def stage_one(_lease):
            calls.append("application_resolution")
            return ResolutionExecution("resolved", uuid4(), None, "verified")

        orchestrator = InvestigationOrchestrator(
            {"application_resolution": stage_one}
        )
        self.assertEqual(orchestrator.missing_stages, STAGE_ORDER[1:])
        with self.assertRaises(PipelineNotReadyError) as raised:
            await orchestrator.run(make_lease())
        self.assertEqual(raised.exception.missing_stages, STAGE_ORDER[1:])
        self.assertEqual(calls, [])

    async def test_stage_one_resolved_runs_all_registered_stages_in_order(self):
        lease = make_lease()
        calls = []

        async def stage_one(received):
            calls.append(("application_resolution", received))
            return ResolutionExecution("resolved", uuid4(), None, "verified")

        handlers = completed_handlers(stage_one)
        for name in STAGE_ORDER[1:]:
            original = handlers[name]

            async def record(received, stage_name=name, inner=original):
                calls.append((stage_name, received))
                return await inner(received)

            handlers[name] = record

        result = await InvestigationOrchestrator(handlers).run(lease)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.completed_stages, STAGE_ORDER)
        self.assertEqual([name for name, _ in calls], list(STAGE_ORDER))
        self.assertTrue(all(received == lease for _, received in calls))

    async def test_stage_one_needs_review_stops_before_documentation_discovery(self):
        lease = make_lease()
        calls = []

        async def stage_one(received):
            calls.append(("application_resolution", received))
            return ResolutionExecution("needs_review", None, uuid4(), "ambiguous_application")

        handlers = completed_handlers(stage_one)
        result = await InvestigationOrchestrator(handlers).run(lease)
        self.assertEqual(result.status, "needs_review")
        self.assertEqual(result.halted_stage, "application_resolution")
        self.assertEqual(result.completed_stages, ())
        self.assertEqual(len(calls), 1)

    async def test_later_stage_review_stops_subsequent_stages(self):
        lease = make_lease()
        calls = []

        async def stage_one(_lease):
            calls.append("application_resolution")
            return ResolutionExecution("resolved", uuid4(), None, "verified")

        handlers = completed_handlers(stage_one)

        async def stage_three(_lease):
            calls.append("managed_oauth_lookup")
            return StageExecutionResult(status="needs_review")

        handlers["managed_oauth_lookup"] = stage_three
        result = await InvestigationOrchestrator(handlers).run(lease)
        self.assertEqual(result.status, "needs_review")
        self.assertEqual(result.halted_stage, "managed_oauth_lookup")
        self.assertEqual(
            calls,
            ["application_resolution", "managed_oauth_lookup"],
        )

    async def test_managed_oauth_lookup_outcomes_are_completed_pipeline_stages(self):
        lease = make_lease()
        for lookup_status in ("supported", "unsupported", "ambiguous", "unavailable"):
            with self.subTest(lookup_status=lookup_status):
                expected = type("LookupResult", (), {"status": lookup_status})()
                stage = FakeManagedOAuthLookupStage(expected)
                handler = ManagedOAuthLookupHandler(stage)
                actual = await handler(lease)
                self.assertEqual(actual.status, "completed")
                self.assertIs(actual.detail, expected)
                self.assertEqual(stage.received, [lease])

    async def test_stage_one_adapter_returns_original_resolution_result(self):
        lease = make_lease()
        expected = ResolutionExecution("resolved", uuid4(), None, "verified")
        stage = FakeApplicationResolutionStage(expected)
        handler = ApplicationResolutionHandler(stage)
        actual = await handler(lease)
        self.assertIs(actual, expected)
        self.assertEqual(stage.received, [lease])

    async def test_stage_one_adapter_rejects_wrong_stage_instance(self):
        with self.assertRaises(TypeError):
            ApplicationResolutionHandler(object())

    async def test_unknown_or_non_callable_handlers_are_rejected(self):
        with self.assertRaises(ValueError):
            InvestigationOrchestrator({"extra_stage": lambda _lease: None})
        with self.assertRaises(ValueError):
            InvestigationOrchestrator({"application_resolution": None})

    async def test_invalid_stage_one_status_is_rejected(self):
        async def invalid(_lease):
            return StageExecutionResult(status="completed")

        with self.assertRaises(StageHandlerContractError):
            await InvestigationOrchestrator(completed_handlers(invalid)).run(make_lease())


if __name__ == "__main__":
    unittest.main()
