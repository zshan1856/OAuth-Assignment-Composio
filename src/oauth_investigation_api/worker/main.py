"""Worker command entry point.

The executable defaults to fail-closed. A controlled idle smoke mode remains
available, while investigation execution requires an explicit environment
opt-in and a fully configured nine-stage pipeline.
"""

import asyncio
import os
import signal
import sys
from typing import Awaitable, Callable, Mapping, Any

from .config import WorkerConfigurationError, WorkerSettings
from .consumer import WorkerQueueConsumer
from .lease import WorkerLeaseRepository
from .lifecycle import run_worker_lifecycle
from .openai_structured_composer import OpenAIStructuredComposer
from .openai_specialized_agent import OpenAISpecializedAgentClient
from .official_identity import OfficialIdentityVerifier, OpenAIResponsesWebSearch
from .orchestrator import (
    InvestigationOrchestrator,
    StageHandler,
    build_investigation_orchestrator,
)
from .runtime import WorkerRuntime
from .supervisor import LeaseSupervisor


def build_production_consumer(
    settings: WorkerSettings,
    *,
    later_stage_handlers: Mapping[str, StageHandler] | None = None,
    guide_composer: Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
    identity_verifier: Callable[[dict[str, Any]], Any] | None = None,
    fetcher: Callable[..., Any] | None = None,
    composio_client: Any | None = None,
    evidence_client: Any | None = None,
    specialized_agent_client: Any | None = None,
    browser_executor_factory: Callable[..., Any] | None = None,
    documentation_searcher: Any | None = None,
) -> WorkerQueueConsumer:
    """Build the real queue consumer, refusing incomplete stage registries.

    Stages 1–6 are registered by the canonical builder. Supplying the agreed
    guide composer registers Stages 7–8. Stage 9 is always the canonical,
    non-overridable publisher and only publishes a Stage 8-validated guide.
    Construction does not claim a queue item.
    """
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
    orchestrator: InvestigationOrchestrator = build_investigation_orchestrator(
        repository,
        later_stage_handlers=later_stage_handlers,
        composio_api_key=settings.composio_api_key,
        composio_client=composio_client,
        identity_verifier=identity_verifier,
        fetcher=fetcher,
        evidence_client=evidence_client,
        browser_executor_factory=browser_executor_factory,
        guide_composer=guide_composer,
        specialized_agent_client=specialized_agent_client,
        documentation_searcher=documentation_searcher,
    )
    orchestrator.assert_ready()
    return WorkerQueueConsumer(
        repository,
        supervisor,
        orchestrator,
        poll_interval_seconds=settings.poll_interval_seconds,
    )


def _install_shutdown_handlers(shutdown_event: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, shutdown_event.set)
        except (NotImplementedError, RuntimeError):
            # Windows and non-main-thread event loops may not support signal handlers.
            pass


async def _run_smoke(settings: WorkerSettings) -> int:
    if not settings.worker_id:
        sys.stderr.write("WORKER_ID is required for worker smoke mode.\n")
        return 2

    shutdown_event = asyncio.Event()
    _install_shutdown_handlers(shutdown_event)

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
        # Deliberately performs no stage work or external side effects.
        await asyncio.Future()

    runtime = WorkerRuntime(
        repository,
        supervisor,
        synthetic_operation,
        poll_interval_seconds=settings.poll_interval_seconds,
    )
    await run_worker_lifecycle(runtime.run, shutdown_event)
    return 0


async def _run_production(settings: WorkerSettings) -> int:
    """Run the actual PostgreSQL queue consumer and nine-stage orchestrator."""
    shutdown_event = asyncio.Event()
    _install_shutdown_handlers(shutdown_event)

    # Fail closed at startup unless the guide composer and specialist-agent
    # clients are configured. Stage 4 validates its extraction model separately.
    guide_composer = OpenAIStructuredComposer.from_environment()
    specialized_agent_client = OpenAISpecializedAgentClient.from_environment()
    # Search discovery is optional and fail-closed. Without OPENAI_API_KEY,
    # Stage 1 keeps its existing human-review path.
    identity_verifier = OfficialIdentityVerifier.from_environment()
    # The same hosted search powers Stage 2's targeted documentation research.
    documentation_searcher = OpenAIResponsesWebSearch.from_environment()
    consumer = build_production_consumer(
        settings,
        guide_composer=guide_composer,
        specialized_agent_client=specialized_agent_client,
        identity_verifier=identity_verifier,
        documentation_searcher=documentation_searcher,
    )
    await run_worker_lifecycle(consumer.run, shutdown_event)
    return 0


async def _run_idle() -> int:
    """Remain alive without loading DB settings or claiming queue work."""
    shutdown_event = asyncio.Event()
    _install_shutdown_handlers(shutdown_event)
    sys.stderr.write(
        "Investigation execution is disabled; worker is idle and will not claim jobs.\n"
    )
    await shutdown_event.wait()
    return 0


def main() -> int:
    # Hosted deployments stay alive but do not load DB credentials, connect to
    # PostgreSQL, or claim queue items until execution is explicitly enabled.
    if (
        os.environ.get("WORKER_ENABLE_INVESTIGATION_PIPELINE") != "1"
        and os.environ.get("WORKER_SMOKE_MODE") != "1"
    ):
        try:
            return asyncio.run(_run_idle())
        except KeyboardInterrupt:
            return 0
        except Exception:
            sys.stderr.write("Worker idle runtime failed; inspect protected worker logs.\n")
            return 1

    try:
        settings = WorkerSettings.from_environment()
    except WorkerConfigurationError:
        sys.stderr.write("Worker configuration is incomplete; refusing to start.\n")
        return 2

    if os.environ.get("WORKER_SMOKE_MODE") == "1":
        try:
            return asyncio.run(_run_smoke(settings))
        except KeyboardInterrupt:
            return 0
        except Exception:
            # Never print a DSN, lease capability, driver exception, or provider payload.
            sys.stderr.write("Worker smoke runtime failed; inspect protected worker logs.\n")
            return 1

    try:
        return asyncio.run(_run_production(settings))
    except KeyboardInterrupt:
        return 0
    except Exception:
        # Do not expose configuration values, provider responses, or database details.
        sys.stderr.write(
            "Investigation worker failed closed; inspect protected worker logs.\n"
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
