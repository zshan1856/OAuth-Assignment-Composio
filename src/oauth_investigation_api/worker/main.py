"""Worker command entry point.

Only the controlled smoke mode is executable. Production queue processing remains
disabled until the approved stage handlers and their recovery semantics exist.
"""

import asyncio
import os
import signal
import sys

from .config import WorkerConfigurationError, WorkerSettings
from .lease import WorkerLeaseRepository
from .lifecycle import run_worker_lifecycle
from .runtime import WorkerRuntime
from .supervisor import LeaseSupervisor


async def _run_smoke(settings: WorkerSettings) -> int:
    if not settings.worker_id:
        sys.stderr.write("WORKER_ID is required for worker smoke mode.\n")
        return 2

    shutdown_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, shutdown_event.set)
        except (NotImplementedError, RuntimeError):
            # Windows and non-main-thread event loops may not support signal handlers.
            pass

    repository = WorkerLeaseRepository(
        settings.database_url,
        settings.worker_id,
        lease_duration_seconds=settings.lease_duration_seconds,
    )
    supervisor = LeaseSupervisor(
        repository,
        renewal_interval_seconds=settings.renewal_interval_seconds,
        renewal_timeout_seconds=settings.renewal_timeout_seconds,
    )

    async def synthetic_operation(_lease, _shutdown_event):
        # Deliberately performs no stage work or external side effects. The process
        # remains inside the supervisor until SIGTERM/SIGINT cancels it.
        await asyncio.Future()

    runtime = WorkerRuntime(
        repository,
        supervisor,
        synthetic_operation,
        poll_interval_seconds=settings.poll_interval_seconds,
    )
    await run_worker_lifecycle(runtime.run, shutdown_event)
    return 0


def main() -> int:
    try:
        settings = WorkerSettings.from_environment()
    except WorkerConfigurationError:
        sys.stderr.write("Worker configuration is incomplete; refusing to start.\n")
        return 2

    if os.environ.get("WORKER_SMOKE_MODE") != "1":
        sys.stderr.write(
            "Production worker execution is disabled until stage handlers are implemented.\n"
        )
        return 2

    try:
        return asyncio.run(_run_smoke(settings))
    except KeyboardInterrupt:
        return 0
    except Exception:
        # Never print a DSN, lease capability, driver exception, or provider payload.
        sys.stderr.write("Worker smoke runtime failed; inspect protected worker logs.\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
