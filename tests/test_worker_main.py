"""Tests for fail-closed construction of the production worker consumer."""
import unittest

from oauth_investigation_api.worker.config import WorkerSettings
from oauth_investigation_api.worker.consumer import WorkerQueueConsumer
from oauth_investigation_api.worker.main import build_production_consumer
from oauth_investigation_api.worker.orchestrator import (
    PipelineNotReadyError,
    STAGE_ORDER,
    StageExecutionResult,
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
    def test_production_consumer_refuses_incomplete_pipeline_before_claiming(self):
        with self.assertRaises(PipelineNotReadyError) as raised:
            build_production_consumer(settings())
        self.assertEqual(raised.exception.missing_stages, STAGE_ORDER[1:])

    def test_production_consumer_uses_orchestrator_when_all_handlers_exist(self):
        later = {}
        for stage_name in STAGE_ORDER[1:]:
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
