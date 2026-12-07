"""Lease supervisor tests use fake repositories and no live database."""
import asyncio
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock
from uuid import uuid4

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
        lease_capability="b" * 64,
    )


class FakeRepository:
    lease_duration_seconds = 30

    def __init__(self, renew=None):
        self.renew = renew or Mock(return_value=None)


class LeaseSupervisorTests(unittest.IsolatedAsyncioTestCase):
    async def test_completed_operation_stops_heartbeat_without_renewal(self):
        repository = FakeRepository()
        supervisor = LeaseSupervisor(
            repository,
            renewal_interval_seconds=0.05,
            renewal_timeout_seconds=0.02,
        )

        result = await supervisor.run(make_lease(), asyncio.sleep(0, result="done"))

        self.assertEqual(result, "done")
        repository.renew.assert_not_called()

    async def test_successful_renewal_keeps_operation_running(self):
        renewed = asyncio.Event()
        release = asyncio.Event()
        loop = asyncio.get_running_loop()

        def renew(_lease):
            # Repository renewal runs in asyncio.to_thread(); marshal the signal
            # back onto the event-loop thread because asyncio.Event is not
            # thread-safe.
            loop.call_soon_threadsafe(renewed.set)

        repository = FakeRepository(renew)
        supervisor = LeaseSupervisor(
            repository,
            renewal_interval_seconds=0.02,
            renewal_timeout_seconds=0.01,
        )

        async def operation():
            await release.wait()
            return "finished"

        task = asyncio.create_task(supervisor.run(make_lease(), operation()))
        await asyncio.wait_for(renewed.wait(), timeout=1)
        self.assertFalse(task.done())
        release.set()

        self.assertEqual(await asyncio.wait_for(task, timeout=1), "finished")

    async def test_renewal_failure_cancels_operation_and_propagates_safe_error(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()

        def renew(_lease):
            raise RuntimeError("sensitive database error and DSN")

        repository = FakeRepository(renew)
        supervisor = LeaseSupervisor(
            repository,
            renewal_interval_seconds=0.02,
            renewal_timeout_seconds=0.01,
        )

        async def operation():
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        task = asyncio.create_task(supervisor.run(make_lease(), operation()))
        await asyncio.wait_for(started.wait(), timeout=1)

        with self.assertRaises(LeaseLostError) as raised:
            await asyncio.wait_for(task, timeout=1)

        self.assertTrue(cancelled.is_set())
        self.assertFalse(raised.exception.cleanup_failed)
        self.assertNotIn("sensitive", str(raised.exception))
        self.assertNotIn("DSN", str(raised.exception))

    async def test_renewal_failure_reports_cleanup_failure_without_leaking_details(self):
        started = asyncio.Event()

        def renew(_lease):
            raise RuntimeError("private database detail")

        supervisor = LeaseSupervisor(
            FakeRepository(renew),
            renewal_interval_seconds=0.02,
            renewal_timeout_seconds=0.01,
        )

        async def operation():
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                raise RuntimeError("cleanup detail")

        task = asyncio.create_task(supervisor.run(make_lease(), operation()))
        await asyncio.wait_for(started.wait(), timeout=1)

        with self.assertRaises(LeaseLostError) as raised:
            await asyncio.wait_for(task, timeout=1)

        self.assertTrue(raised.exception.cleanup_failed)
        self.assertNotIn("private database detail", str(raised.exception))
        self.assertNotIn("cleanup detail", str(raised.exception))

    async def test_operation_lease_error_is_not_misclassified_as_renewal_loss(self):
        repository = FakeRepository()
        supervisor = LeaseSupervisor(
            repository,
            renewal_interval_seconds=0.05,
            renewal_timeout_seconds=0.02,
        )

        async def operation():
            raise LeaseLostError()

        with self.assertRaises(LeaseLostError) as raised:
            await supervisor.run(make_lease(), operation())

        self.assertFalse(raised.exception.cleanup_failed)
        repository.renew.assert_not_called()

    def test_non_finite_renewal_bounds_are_rejected(self):
        for interval, timeout in (
            (float("nan"), 0.01),
            (float("inf"), 0.01),
            (0.02, float("nan")),
            (0.02, float("inf")),
        ):
            with self.subTest(interval=interval, timeout=timeout):
                with self.assertRaises(ValueError):
                    LeaseSupervisor(
                        FakeRepository(),
                        renewal_interval_seconds=interval,
                        renewal_timeout_seconds=timeout,
                    )

    async def test_caller_cancellation_cancels_operation_and_heartbeat(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()
        repository = FakeRepository()
        supervisor = LeaseSupervisor(
            repository,
            renewal_interval_seconds=1,
            renewal_timeout_seconds=0.1,
        )

        async def operation():
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        task = asyncio.create_task(supervisor.run(make_lease(), operation()))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await task

        self.assertTrue(cancelled.is_set())
        repository.renew.assert_not_called()

    async def test_renewal_timeout_is_treated_as_lease_loss(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()

        def renew(_lease):
            import time
            time.sleep(0.15)

        supervisor = LeaseSupervisor(
            FakeRepository(renew),
            renewal_interval_seconds=0.02,
            renewal_timeout_seconds=0.01,
        )

        async def operation():
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        task = asyncio.create_task(supervisor.run(make_lease(), operation()))
        await asyncio.wait_for(started.wait(), timeout=1)
        with self.assertRaises(LeaseLostError):
            await asyncio.wait_for(task, timeout=1)

        self.assertTrue(cancelled.is_set())


if __name__ == "__main__":
    unittest.main()
