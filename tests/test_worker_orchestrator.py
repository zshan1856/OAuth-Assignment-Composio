"""Tests for ordered nine-stage orchestration and the Stage 1 adapter."""
import asyncio
from datetime import datetime, timedelta, timezone
import unittest
from uuid import uuid4

from oauth_investigation_api.worker.application_resolution import ResolutionExecution
from oauth_investigation_api.worker.evidence_extraction import EvidenceExtractionExecution
from oauth_investigation_api.worker.test_planning import TestPlanningExecution
from oauth_investigation_api.worker.lease import WorkerLease
from oauth_investigation_api.worker.guide_publication_stage import GuidePublicationStage
from oauth_investigation_api.worker.orchestrator import (
    ApplicationResolutionHandler,
    EvidenceExtractionHandler,
    GuidePublicationHandler,
    TestPlanningHandler,
    InvestigationOrchestrator,
    PipelineNotReadyError,
    StageExecutionResult,
    StageHandlerContractError,
    STAGE_ORDER,
    build_investigation_orchestrator,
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


class InvestigationOrchestratorTests(unittest.IsolatedAsyncioTestCase):
    async def test_canonical_builder_registers_stage_three_without_optional_api_key(self):
        orchestrator = build_investigation_orchestrator(object(), composio_api_key=None)
        self.assertEqual(orchestrator.missing_stages, STAGE_ORDER[6:8])
        self.assertIsInstance(orchestrator._handlers["guide_publication"], GuidePublicationHandler)
        self.assertIsInstance(orchestrator._handlers["guide_publication"]._stage, GuidePublicationStage)

    async def test_canonical_builder_injects_one_specialist_client_into_all_three_agents(self):
        async def specialist_client(_agent_name, _context):
            return {}

        orchestrator = build_investigation_orchestrator(
            object(), specialized_agent_client=specialist_client
        )
        resolver = orchestrator._handlers["application_resolution"]._stage
        discovery = orchestrator._handlers["documentation_discovery"]
        planner = orchestrator._handlers["test_planning"]._stage

        self.assertIs(resolver.agent_client, specialist_client)
        self.assertIs(discovery.agent_client, specialist_client)
        self.assertIs(planner.agent_client, specialist_client)

    async def test_canonical_builder_registers_stage_eight_with_stage_seven_composer(self):
        async def composer(_context, _schema):
            return {}

        orchestrator = build_investigation_orchestrator(
            object(), guide_composer=composer
        )
        self.assertEqual(orchestrator.missing_stages, ())
        self.assertIsInstance(orchestrator._handlers["guide_publication"], GuidePublicationHandler)

    async def test_canonical_builder_always_registers_deterministic_stage_nine_publisher(self):
        async def composer(_context, _schema):
            return {}

        orchestrator = build_investigation_orchestrator(object(), guide_composer=composer)
        publisher = orchestrator._handlers["guide_publication"]
        self.assertIsInstance(publisher, GuidePublicationHandler)
        self.assertIsInstance(publisher._stage, GuidePublicationStage)

    async def test_guide_publication_handler_adapts_validated_publication_result(self):
        expected = type("PublicationResult", (), {
            "status": "completed", "detail": {"publication_status": "published"}
        })()

        class FakePublicationStage:
            async def execute(self, lease):
                self.received = lease
                return expected

        lease = make_lease()
        stage = FakePublicationStage()
        result = await GuidePublicationHandler(stage)(lease)
        self.assertEqual(result.status, "completed")
        self.assertIs(result.detail, expected)
        self.assertEqual(stage.received, lease)

    async def test_guide_publication_handler_rejects_unexpected_stage_status(self):
        class FakePublicationStage:
            async def execute(self, _lease):
                return type("PublicationResult", (), {"status": "needs_review"})()

        with self.assertRaises(StageHandlerContractError):
            await GuidePublicationHandler(FakePublicationStage())(make_lease())

    async def test_canonical_builder_rejects_publication_handler_override(self):
        with self.assertRaises(ValueError):
            build_investigation_orchestrator(
                object(),
                later_stage_handlers={"guide_publication": lambda _lease: None},
            )

    async def test_canonical_builder_does_not_allow_test_planning_override(self):
        with self.assertRaises(ValueError):
            build_investigation_orchestrator(
                object(), later_stage_handlers={"test_planning": lambda _lease: None}
            )

    async def test_test_planning_partial_is_a_completed_stage_execution(self):
        expected = TestPlanningExecution("partial", 8, "coverage_gaps_present")

        class FakeStage:
            async def execute(self, _lease):
                return expected

        result = await TestPlanningHandler(FakeStage())(make_lease())
        self.assertEqual(result.status, "completed")
        self.assertIs(result.detail, expected)

    async def test_test_planning_blocked_halts_pipeline(self):
        expected = TestPlanningExecution("blocked", 0, "evidence_extraction_output_missing")

        class FakeStage:
            async def execute(self, _lease):
                return expected

        result = await TestPlanningHandler(FakeStage())(make_lease())
        self.assertEqual(result.status, "blocked")
        self.assertIs(result.detail, expected)

    async def test_evidence_extraction_partial_is_a_completed_stage_execution(self):
        expected = EvidenceExtractionExecution("partial", 2, "coverage_incomplete")

        class FakeStage:
            async def execute(self, _lease):
                return expected

        result = await EvidenceExtractionHandler(FakeStage())(make_lease())
        self.assertEqual(result.status, "completed")
        self.assertIs(result.detail, expected)

    async def test_evidence_extraction_blocked_halts_pipeline(self):
        expected = EvidenceExtractionExecution("blocked", 0, "openai_api_key_missing")

        class FakeStage:
            async def execute(self, _lease):
                return expected

        result = await EvidenceExtractionHandler(FakeStage())(make_lease())
        self.assertEqual(result.status, "blocked")
        self.assertIs(result.detail, expected)

    async def test_canonical_builder_does_not_allow_evidence_stage_override(self):
        with self.assertRaises(ValueError):
            build_investigation_orchestrator(
                object(),
                later_stage_handlers={"evidence_extraction": lambda _lease: None},
            )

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
