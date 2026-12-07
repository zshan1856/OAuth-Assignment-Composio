"""Queue consumer tests use fake repositories and synthetic run handlers only."""
import asyncio
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock
from uuid import uuid4

from oauth_investigation_api.worker.consumer import WorkerQueueConsumer
from oauth_investigation_api.worker.lease import WorkerLease
from oauth_investigation_api.worker.supervisor import LeaseLostError, LeaseSupervisor


def make_lease():
    now = datetime.now(timezone.utc)
    return WorkerLease(
        run_id=uuid4(),
        investigation_id=uuid4(),
        run_number=1,
        execution_mode="initial",
        lease_generation=1,
        lease_expires_at=now + timedelta(minutes=5),
        lease_capability="c" * 64,
    )


class FakeRepository:
    lease_duration_seconds = 30

    def __init__(self, leases=()):
        self.leases = list(leases)
        self.claim_count = 0
        self.renew = Mock(return_value=None)

    def claim_next(self):
        self.claim_count += 1
        return self.leases.pop(0) if self.leases else None


class WorkerQueueConsumerTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_queue_returns_false(self):
        repository = FakeRepository()
        supervisor = LeaseSupervisor(repository, renewal_interval_seconds=0.05)
        consumer = WorkerQueueConsumer(repository, supervisor, Mock())

        self.assertFalse(await consumer.run_once())
        self.assertEqual(repository.claim_count, 1)

    async def test_claimed_run_is_passed_to_handler_under_supervision(self):
        lease = make_lease()
        repository = FakeRepository([lease])
        supervisor = LeaseSupervisor(repository, renewal_interval_seconds=0.05)
        handled = []

        async def handler(received):
            handled.append(received)

        consumer = WorkerQueueConsumer(repository, supervisor, handler)
        self.assertTrue(await consumer.run_once())
        self.assertEqual(handled, [lease])
        self.assertEqual(repository.claim_count, 1)

    async def test_shutdown_before_claim_does_not_poll_database(self):
        repository = FakeRepository([make_lease()])
        supervisor = LeaseSupervisor(repository, renewal_interval_seconds=0.05)
        shutdown = asyncio.Event()
        shutdown.set()
        consumer = WorkerQueueConsumer(repository, supervisor, Mock())

        self.assertFalse(await consumer.run_once(shutdown))
        self.assertEqual(repository.claim_count, 0)

    async def test_shutdown_racing_with_claim_does_not_start_handler(self):
        lease = make_lease()
        repository = FakeRepository([lease])
        supervisor = LeaseSupervisor(repository, renewal_interval_seconds=0.05)
        shutdown = asyncio.Event()
        original_claim = repository.claim_next

        def claim_and_signal_shutdown():
            lease_result = original_claim()
            shutdown.set()
            return lease_result

        repository.claim_next = claim_and_signal_shutdown
        handled = []

        async def handler(received):
            handled.append(received)

        consumer = WorkerQueueConsumer(repository, supervisor, handler)
        self.assertTrue(await consumer.run_once(shutdown))
        self.assertEqual(handled, [])
        self.assertEqual(repository.claim_count, 1)

    async def test_lease_loss_cancels_active_handler(self):
        lease = make_lease()
        repository = FakeRepository([lease])
        repository.renew.side_effect = RuntimeError("private database detail")
        supervisor = LeaseSupervisor(
            repository,
            renewal_interval_seconds=0.02,
            renewal_timeout_seconds=0.01,
        )
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def handler(_received):
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        consumer = WorkerQueueConsumer(repository, supervisor, handler)
        task = asyncio.create_task(consumer.run_once())
        await asyncio.wait_for(started.wait(), timeout=1)
        with self.assertRaises(LeaseLostError):
            await asyncio.wait_for(task, timeout=1)

        self.assertTrue(cancelled.is_set())
        self.assertEqual(repository.claim_count, 1)

    async def test_handler_failure_propagates_and_is_not_silently_retried(self):
        lease = make_lease()
        repository = FakeRepository([lease])
        supervisor = LeaseSupervisor(repository, renewal_interval_seconds=0.05)

        async def handler(_received):
            raise RuntimeError("synthetic handler failure")

        consumer = WorkerQueueConsumer(repository, supervisor, handler)
        with self.assertRaisesRegex(RuntimeError, "synthetic handler failure"):
            await consumer.run_once()
        self.assertEqual(repository.claim_count, 1)

    async def test_invalid_poll_interval_is_rejected(self):
        repository = FakeRepository()
        supervisor = LeaseSupervisor(repository)
        for value in (True, 0, 0.01, 61, float("inf")):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    WorkerQueueConsumer(repository, supervisor, Mock(), poll_interval_seconds=value)


if __name__ == "__main__":
    unittest.main()
