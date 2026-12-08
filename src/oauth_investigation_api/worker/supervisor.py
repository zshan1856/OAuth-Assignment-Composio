"""Lease renewal supervision for cancellable worker operations.

The supervisor does not claim work or implement stage orchestration. It wraps one
already-claimed lease and prevents an operation from continuing after renewal loss.
"""
from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable
from typing import Any, TypeVar

from .lease import WorkerLease


T = TypeVar("T")


class LeaseLostError(RuntimeError):
    """The worker could not prove that it still owns its lease."""

    def __init__(self) -> None:
        super().__init__(
            "Worker lease renewal failed; the active operation was cancelled."
        )
        self.cleanup_failed = False


class LeaseSupervisor:
    """Renew a lease while one cancellable operation is active.

    The repository's synchronous Psycopg renewal call runs in a thread so a slow
    database call cannot block the event loop from cancelling the work task.
    Cancelling the await does not stop an already-running thread; a late renewal
    may complete, but the supervised operation is still cancelled and cannot
    continue. Worker stage code must cooperate with asyncio cancellation, and
    any subprocesses it starts must be terminated and awaited during cleanup.
    """

    def __init__(
        self,
        repository: Any,
        *,
        renewal_interval_seconds: float | None = None,
        renewal_timeout_seconds: float | None = None,
    ) -> None:
        duration = getattr(repository, "lease_duration_seconds", None)
        if (
            isinstance(duration, bool)
            or not isinstance(duration, int)
            or duration < 30
            or duration > 3600
        ):
            raise ValueError("Repository lease duration is invalid.")

        interval = duration / 3 if renewal_interval_seconds is None else renewal_interval_seconds
        if (
            isinstance(interval, bool)
            or not isinstance(interval, (int, float))
            or not math.isfinite(interval)
            or interval <= 0
            or interval >= duration
        ):
            raise ValueError("Lease renewal interval must be positive and shorter than the lease.")

        timeout = min(10.0, float(interval) / 2) if renewal_timeout_seconds is None else renewal_timeout_seconds
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
            or timeout >= interval
        ):
            raise ValueError("Lease renewal timeout must be positive and shorter than its interval.")

        renew = getattr(repository, "renew", None)
        if not callable(renew):
            raise ValueError("A worker lease repository with renew() is required.")

        self._repository = repository
        self.renewal_interval_seconds = float(interval)
        self.renewal_timeout_seconds = float(timeout)

    async def _heartbeat(self, lease: WorkerLease) -> None:
        while True:
            await asyncio.sleep(self.renewal_interval_seconds)
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(self._repository.renew, lease),
                    timeout=self.renewal_timeout_seconds,
                )
            except Exception:
                # Do not propagate driver details, DSNs, or capability material.
                raise LeaseLostError() from None

    async def run(self, lease: WorkerLease, operation: Awaitable[T]) -> T:
        """Run one operation, cancelling it if renewal fails or caller shuts down."""
        if not isinstance(lease, WorkerLease):
            if hasattr(operation, "close"):
                operation.close()
            raise TypeError("A valid in-memory worker lease is required.")

        work_task = asyncio.ensure_future(operation)
        heartbeat_task = asyncio.create_task(
            self._heartbeat(lease),
            name=f"oauth-lease-heartbeat-{lease.run_id}",
        )

        try:
            done, _ = await asyncio.wait(
                {work_task, heartbeat_task},
                return_when=asyncio.FIRST_COMPLETED,
            )

            # If both complete in the same loop turn, renewal failure wins.
            if heartbeat_task in done:
                try:
                    await heartbeat_task
                except LeaseLostError as error:
                    if not work_task.done():
                        work_task.cancel()
                    results = await asyncio.gather(work_task, return_exceptions=True)
                    if results and isinstance(results[0], BaseException) and not isinstance(
                        results[0], asyncio.CancelledError
                    ):
                        error.cleanup_failed = True
                    raise error from None
                raise RuntimeError("Lease heartbeat stopped unexpectedly.")

            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)
            return await work_task

        except BaseException:
            if not work_task.done():
                work_task.cancel()
            if not heartbeat_task.done():
                heartbeat_task.cancel()
            await asyncio.gather(
                work_task,
                heartbeat_task,
                return_exceptions=True,
            )
            raise
