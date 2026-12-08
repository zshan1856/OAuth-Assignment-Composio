"""Single-active-run worker loop with injected, lease-supervised operations.

The runtime remains a generic lease-supervised loop. The executable selects
either the controlled smoke operation or the configured production queue consumer.
"""
from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable
from typing import Any

from .lease import WorkerLease
from .supervisor import LeaseSupervisor


WorkerOperation = Callable[[WorkerLease, asyncio.Event], Awaitable[Any]]


class WorkerRuntime:
    """Poll and claim sequentially, supervising at most one active run."""

    def __init__(
        self,
        repository: Any,
        supervisor: LeaseSupervisor,
        operation: WorkerOperation,
        *,
        poll_interval_seconds: float = 1.0,
    ) -> None:
        if (
            isinstance(poll_interval_seconds, bool)
            or not isinstance(poll_interval_seconds, (int, float))
            or not math.isfinite(poll_interval_seconds)
            or poll_interval_seconds <= 0
        ):
            raise ValueError("Worker poll interval must be positive.")
        if not callable(operation):
            raise ValueError("A worker operation handler is required.")
        if not callable(getattr(repository, "claim_next", None)):
            raise ValueError("A worker lease repository with claim_next() is required.")

        self._repository = repository
        self._supervisor = supervisor
        self._operation = operation
        self.poll_interval_seconds = float(poll_interval_seconds)

    async def run(
        self,
        shutdown_event: asyncio.Event,
        *,
        max_claims: int | None = None,
    ) -> None:
        """Run a sequential claim loop until shutdown or an optional claim limit."""
        if max_claims is not None and (
            isinstance(max_claims, bool) or not isinstance(max_claims, int) or max_claims < 1
        ):
            raise ValueError("Worker claim limit must be a positive integer.")

        claimed = 0
        while not shutdown_event.is_set():
            lease = await asyncio.to_thread(self._repository.claim_next)
            if shutdown_event.is_set():
                return

            if lease is None:
                try:
                    await asyncio.wait_for(
                        shutdown_event.wait(),
                        timeout=self.poll_interval_seconds,
                    )
                except TimeoutError:
                    pass
                continue

            await self._supervisor.run(lease, self._operation(lease, shutdown_event))
            claimed += 1
            if max_claims is not None and claimed >= max_claims:
                shutdown_event.set()
                return
