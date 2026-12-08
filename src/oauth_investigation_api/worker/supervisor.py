"""Lease renewal supervision for one active worker operation.

The repository is responsible for performing the authoritative, fenced
PostgreSQL renewal. This module only supervises that operation and stops it
when renewal can no longer be confirmed.
"""

import asyncio
import math
from collections.abc import Awaitable
from typing import Protocol, TypeVar

from .lease import WorkerLease


T = TypeVar("T")


class LeaseRepository(Protocol):
    """Synchronous repository contract used by the lease supervisor."""

    def renew(self, lease: WorkerLease) -> object:
        """Renew the lease or raise when ownership can no longer be proven."""


class LeaseLostError(RuntimeError):
    """Safe public error raised after lease ownership can no longer be proven."""

    def __init__(self, *, cleanup_failed: bool = False) -> None:
        self.cleanup_failed = cleanup_failed
        super().__init__("Worker lease was lost; execution was stopped.")


class LeaseSupervisor:
    """Run an operation while periodically renewing its worker lease.

    Renewal is delegated to a worker repository in a thread so that a
    synchronous database driver cannot block the asyncio event loop.
    """

    def __init__(
        self,
        repository: LeaseRepository,
        *,
        renewal_interval_seconds: float,
        renewal_timeout_seconds: float,
    ) -> None:
        for name, value in (
            ("renewal_interval_seconds", renewal_interval_seconds),
            ("renewal_timeout_seconds", renewal_timeout_seconds),
        ):
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be a positive finite number.")

        self._repository = repository
        self._renewal_interval_seconds = float(renewal_interval_seconds)
        self._renewal_timeout_seconds = float(renewal_timeout_seconds)

    async def _heartbeat(self, lease: WorkerLease) -> None:
        """Renew until cancelled or the repository reports an unsuccessful renewal."""
        while True:
            await asyncio.sleep(self._renewal_interval_seconds)
            renewed = await asyncio.wait_for(
                asyncio.to_thread(self._repository.renew, lease),
                timeout=self._renewal_timeout_seconds,
            )
            # Repositories may return None on success and signal failure by
            # raising. Explicit False is also treated as a rejected renewal.
            if renewed is False:
                raise RuntimeError("Lease renewal was rejected.")

    @staticmethod
    async def _cancel_and_wait(task: asyncio.Task[object]) -> bool:
        """Cancel a task and report whether its cancellation cleanup failed."""
        if not task.done():
            task.cancel()

        try:
            await task
        except asyncio.CancelledError:
            return False
        except Exception:
            return True
        return False

    async def run(self, lease: WorkerLease, operation: Awaitable[T]) -> T:
        """Run an awaitable while the lease heartbeat remains healthy.

        A renewal error or timeout cancels the protected operation and raises
        a sanitised LeaseLostError. Caller cancellation is preserved after
        both child tasks have been asked to stop.
        """
        operation_task: asyncio.Task[T] = asyncio.ensure_future(operation)
        heartbeat_task = asyncio.create_task(
            self._heartbeat(lease),
            name="oauth-worker-lease-heartbeat",
        )

        try:
            done, _ = await asyncio.wait(
                {operation_task, heartbeat_task},
                return_when=asyncio.FIRST_COMPLETED,
            )

            # Give lease loss precedence if the operation and heartbeat finish
            # in the same event-loop turn.
            if heartbeat_task in done:
                cleanup_failed = False
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    raise
                except Exception:
                    cleanup_failed = await self._cancel_and_wait(operation_task)
                    raise LeaseLostError(cleanup_failed=cleanup_failed) from None

                # The heartbeat is designed to run until cancelled. A normal
                # return would therefore also mean the lease is unmonitored.
                cleanup_failed = await self._cancel_and_wait(operation_task)
                raise LeaseLostError(cleanup_failed=cleanup_failed)

            result = await operation_task
            # The operation may have completed just before the heartbeat
            # failed. Recheck without yielding so a simultaneous lease-loss
            # signal cannot be silently discarded with the operation result.
            if heartbeat_task.done():
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    raise
                except Exception:
                    raise LeaseLostError() from None
                raise LeaseLostError()
            return result
        except asyncio.CancelledError:
            await self._cancel_and_wait(operation_task)
            raise
        finally:
            if not heartbeat_task.done():
                heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)
