"""Single-concurrency, lease-fenced PostgreSQL queue consumer.

This module deliberately accepts the run handler as a dependency. It does not
invent stage behaviour or mark a run complete: the handler must persist the
contracted stage/domain writes and lifecycle events under the current lease.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from .lease import WorkerLease
from .supervisor import LeaseSupervisor

RunHandler = Callable[[WorkerLease], Awaitable[None]]


class WorkerQueueConsumer:
    """Poll and execute at most one claimed run at a time in this process."""

    def __init__(
        self,
        repository: Any,
        supervisor: LeaseSupervisor,
        run_handler: RunHandler,
        *,
        poll_interval_seconds: float = 2.0,
    ) -> None:
        if not callable(getattr(repository, "claim_next", None)):
            raise ValueError("A worker lease repository with claim_next() is required.")
        if not isinstance(supervisor, LeaseSupervisor):
            raise ValueError("A lease supervisor is required.")
        if not callable(run_handler):
            raise ValueError("A run handler is required before queue consumption is enabled.")
        if (
            isinstance(poll_interval_seconds, bool)
            or not isinstance(poll_interval_seconds, (int, float))
            or poll_interval_seconds < 0.1
            or poll_interval_seconds > 60
        ):
            raise ValueError("Worker poll interval must be between 0.1 and 60 seconds.")

        self._repository = repository
        self._supervisor = supervisor
        self._run_handler = run_handler
        self.poll_interval_seconds = float(poll_interval_seconds)

    async def run_once(self, shutdown_event: asyncio.Event | None = None) -> bool:
        """Claim and supervise one run; return False when no work is available.

        Claiming runs in a thread so a database connection attempt cannot block
        the event loop. Shielding ensures caller cancellation does not abandon a
        still-running claim thread. If shutdown races with a successful claim,
        the lease is intentionally left for database expiry/reclaim; no work is
        started after shutdown has been observed.
        """
        if shutdown_event is not None and shutdown_event.is_set():
            return False

        claim_task = asyncio.create_task(asyncio.to_thread(self._repository.claim_next))
        try:
            lease = await asyncio.shield(claim_task)
        except asyncio.CancelledError:
            # Do not leave a claim thread unobserved. The database lease remains
            # the recovery mechanism if the claim committed during shutdown.
            try:
                await claim_task
            except Exception:
                pass
            raise

        if lease is None:
            return False
        if not isinstance(lease, WorkerLease):
            raise RuntimeError("Worker claim returned an invalid lease object.")
        if shutdown_event is not None and shutdown_event.is_set():
            return True

        await self._supervisor.run(lease, self._run_handler(lease))
        return True

    async def run(self, shutdown_event: asyncio.Event) -> None:
        """Poll continuously until shutdown; unexpected repository/handler errors fail fast."""
        while not shutdown_event.is_set():
            worked = await self.run_once(shutdown_event)
            if worked:
                continue
            try:
                await asyncio.wait_for(
                    shutdown_event.wait(),
                    timeout=self.poll_interval_seconds,
                )
            except TimeoutError:
                continue
