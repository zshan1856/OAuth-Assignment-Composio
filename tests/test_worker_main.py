"""Tests for fail-closed construction of the production worker consumer."""
import asyncio
import unittest

from oauth_investigation_api.worker.config import WorkerSettings
from oauth_investigation_api.worker.consumer import WorkerQueueConsumer
from oauth_investigation_api.worker.main import build_production_consumer
from oauth_investigation_api.worker.orchestrator import (
    GuidePublicationApprovalGate,
    PipelineNotReadyError,
    STAGE_ORDER,
    StageExecutionResult,
    build_investigation_orchestrator,
)


def settings():
    return WorkerSettings(
        database_url="postgresql://oauth_worker:synthetic@localhost/oauth_test",
        worker_id="ci-orchestrator-construction",
        lease_duration_seconds=300,
        poll_interval_seconds=2.0,
        renewal_interval_seconds=10.0,
        renewal_timeout_seconds=3.0,
    )


class ProductionConsumerFactoryTests(unittest.TestCase):
    def test_documentation_discovery_is_canonical_stage_two(self):
        orchestrator = build_investigation_orchestrator(object())
        self.assertEqual(orchestrator.missing_stages, STAGE_ORDER[6:8])
        with self.assertRaises(ValueError):
            build_investigation_orchestrator(
                object(),
                later_stage_handlers={
                    "documentation_discovery": lambda _lease: None
                },
            )
        with self.assertRaises(ValueError):
            build_investigation_orchestrator(
                object(),
                later_stage_handlers={
                    "evidence_extraction": lambda _lease: None
                },
            )

    def test_production_consumer_refuses_incomplete_pipeline_before_claiming(self):
        with self.assertRaises(PipelineNotReadyError) as raised:
            build_production_consumer(settings())
        self.assertEqual(raised.exception.missing_stages, STAGE_ORDER[6:8])

    def test_stages_seven_and_eight_are_registered_only_when_a_composer_is_injected(self):
        async def composer(_context, _schema):
            return {}

        orchestrator = build_investigation_orchestrator(
            object(),
            guide_composer=composer,
        )
        self.assertEqual(orchestrator.missing_stages, ())
        gate = orchestrator._handlers["guide_publication"]
        self.assertIsInstance(gate, GuidePublicationApprovalGate)
        result = asyncio.run(gate(object()))
        self.assertEqual(result.status, "blocked")
        self.assertEqual(
            result.detail,
            {"reason": "explicit_user_approval_required"},
        )

        consumer = build_production_consumer(settings(), guide_composer=composer)
        self.assertIsInstance(consumer, WorkerQueueConsumer)

    def test_production_consumer_uses_orchestrator_when_all_handlers_exist(self):
        later = {}
        for stage_name in STAGE_ORDER[6:8]:
            async def completed(_lease, _name=stage_name):
                return StageExecutionResult(status="completed", detail=_name)
            later[stage_name] = completed

        consumer = build_production_consumer(
            settings(),
            later_stage_handlers=later,
        )
        self.assertIsInstance(consumer, WorkerQueueConsumer)
        self.assertEqual(consumer.poll_interval_seconds, 2.0)


if __name__ == "__main__":
    unittest.main()
