"""Worker runtime tests use synthetic leases and no live database."""
import asyncio
from datetime import datetime, timedelta, timezone
import unittest
from uuid import uuid4

from oauth_investigation_api.worker.lease import WorkerLease
from oauth_investigation_api.worker.lifecycle import run_worker_lifecycle
from oauth_investigation_api.worker.runtime import WorkerRuntime
from oauth_investigation_api.worker.supervisor import LeaseSupervisor


def make_lease():
    now = datetime.now(timezone.utc)
    return WorkerLease(
        run_id=uuid4(),
        investigation_id=uuid4(),
        run_number=1,
        execution_mode="initial",
        lease_generation=1,
        lease_expires_at=now + timedelta(seconds=30),
        lease_capability="c" * 64,
    )


class FakeRepository:
    lease_duration_seconds = 30

    def __init__(self):
        self.claims = 0
        self.renewals = 0
        self.lease = make_lease()

    def claim_next(self):
        self.claims += 1
        if self.claims == 1:
            return self.lease
        return None

    def renew(self, _lease):
        self.renewals += 1


class WorkerRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_processes_one_claim_at_a_time_and_stops_at_limit(self):
        repository = FakeRepository()
        shutdown = asyncio.Event()
        active = 0
        max_active = 0

        async def operation(_lease, _shutdown):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.01)
            active -= 1

        runtime = WorkerRuntime(
            repository,
            LeaseSupervisor(repository, renewal_interval_seconds=1, renewal_timeout_seconds=0.2),
            operation,
            poll_interval_seconds=0.01,
        )
        await runtime.run(shutdown, max_claims=1)

        self.assertEqual(repository.claims, 1)
        self.assertEqual(max_active, 1)
        self.assertTrue(shutdown.is_set())

    async def test_shutdown_cancels_active_supervised_operation_cleanly(self):
        repository = FakeRepository()
        shutdown = asyncio.Event()
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def operation(_lease, _shutdown):
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        runtime = WorkerRuntime(
            repository,
            LeaseSupervisor(repository, renewal_interval_seconds=1, renewal_timeout_seconds=0.2),
            operation,
            poll_interval_seconds=0.01,
        )
        task = asyncio.create_task(run_worker_lifecycle(runtime.run, shutdown))
        await asyncio.wait_for(started.wait(), timeout=1)
        shutdown.set()
        await asyncio.wait_for(task, timeout=1)

        self.assertTrue(cancelled.is_set())
        self.assertEqual(repository.claims, 1)

    async def test_runtime_does_not_claim_when_shutdown_is_already_requested(self):
        repository = FakeRepository()
        shutdown = asyncio.Event()
        shutdown.set()

        async def operation(_lease, _shutdown):
            self.fail("No operation should run after shutdown.")

        runtime = WorkerRuntime(
            repository,
            LeaseSupervisor(repository, renewal_interval_seconds=1, renewal_timeout_seconds=0.2),
            operation,
        )
        await runtime.run(shutdown)
        self.assertEqual(repository.claims, 0)


if __name__ == "__main__":
    unittest.main()
