"""Reusable graceful-shutdown primitive for the future worker claim loop."""

import asyncio
from collections.abc import Awaitable, Callable


WorkerLoop = Callable[[asyncio.Event], Awaitable[None]]


async def run_worker_lifecycle(
    worker_loop: WorkerLoop | None,
    shutdown_event: asyncio.Event,
) -> None:
    """Run an injected worker loop and cancel it cleanly when shutdown is requested.

    No queue consumer is registered in Runtime Foundation. The production entry
    point therefore fails closed until a lease-fenced worker loop is implemented.
    """
    if worker_loop is None:
        raise RuntimeError("No worker execution loop is registered.")

    task = asyncio.create_task(worker_loop(shutdown_event), name="oauth-worker-loop")
    shutdown_waiter = asyncio.create_task(shutdown_event.wait(), name="oauth-worker-shutdown")
    try:
        done, _ = await asyncio.wait(
            {task, shutdown_waiter},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if task in done:
            await task
            if not shutdown_event.is_set():
                raise RuntimeError("Worker execution loop exited unexpectedly.")
            return
        shutdown_event.set()
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            # Cancellation is the expected shutdown path. Any other exception
            # raised by the worker during cancellation cleanup must propagate.
            pass
    finally:
        shutdown_waiter.cancel()
        await asyncio.gather(shutdown_waiter, return_exceptions=True)
