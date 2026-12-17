"""Ordered orchestration for the frozen nine-stage investigation pipeline.

The orchestrator refuses to start until every agreed stage handler is registered.
It also projects the final investigation lifecycle through the existing append-event
function, under the same lease-fenced worker architecture.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Mapping
from uuid import uuid4

from .application_resolution import (
    ApplicationResolutionStage,
    ResolutionExecution,
    VerifiedApplicationIdentity,
    _append_event,
    _timestamp,
)
from .documentation_discovery import DocumentationDiscoveryStage
from .managed_oauth_lookup import ComposioManagedOAuthClient, ComposioManagedOAuthLookupStage
from .evidence_extraction import EvidenceExtractionStage
from .test_planning import TestPlanningStage
from .browser_execution import BrowserExecutionStage
from .guide_composition_stage import GuideCompositionStage
from .guide_validation_stage import GuideValidationStage
from .guide_publication_stage import GuidePublicationStage
from .lease import WorkerLease
from oauth_investigation_api.worker.usage import current_ledger, set_stage, start_ledger


STAGE_ORDER = (
    "application_resolution",
    "documentation_discovery",
    "managed_oauth_lookup",
    "evidence_extraction",
    "test_planning",
    "browser_execution",
    "guide_composition",
    "guide_validation",
    "guide_publication",
)

StageHandler = Callable[[WorkerLease], Awaitable[Any]]


class PipelineNotReadyError(RuntimeError):
    """Raised before execution when one or more agreed stage handlers are absent."""

    def __init__(self, missing_stages: tuple[str, ...]) -> None:
        self.missing_stages = missing_stages
        super().__init__(
            "Investigation pipeline is not ready; missing stage handlers: "
            + ", ".join(missing_stages)
        )


class StageHandlerContractError(RuntimeError):
    """A stage handler returned an outcome outside its internal execution contract."""


@dataclass(frozen=True)
class StageExecutionResult:
    """Common internal result for stages after Application Resolution."""

    status: str
    detail: Any = None


@dataclass(frozen=True)
class InvestigationExecutionResult:
    """Result of one ordered investigation execution."""

    status: str
    completed_stages: tuple[str, ...]
    halted_stage: str | None = None
    stage_result: Any = None


class ApplicationResolutionHandler:
    """Adapt the approved ApplicationResolutionStage to the pipeline handler contract."""

    def __init__(self, stage: ApplicationResolutionStage) -> None:
        if not callable(getattr(stage, "execute", None)):
            raise TypeError("An ApplicationResolutionStage-compatible object is required.")
        self._stage = stage

    async def __call__(self, lease: WorkerLease) -> ResolutionExecution:
        return await self._stage.execute(lease)


class ManagedOAuthLookupHandler:
    """Adapt lookup outcomes to the pipeline's stage-execution contract."""

    def __init__(self, stage: ComposioManagedOAuthLookupStage) -> None:
        if not callable(getattr(stage, "execute", None)):
            raise TypeError("A ComposioManagedOAuthLookupStage-compatible object is required.")
        self._stage = stage

    async def __call__(self, lease: WorkerLease) -> StageExecutionResult:
        result = await self._stage.execute(lease)
        return StageExecutionResult(status="completed", detail=result)


class EvidenceExtractionHandler:
    """Adapt evidence quality outcomes to the pipeline execution contract."""

    def __init__(self, stage: EvidenceExtractionStage) -> None:
        if not callable(getattr(stage, "execute", None)):
            raise TypeError("An EvidenceExtractionStage-compatible object is required.")
        self._stage = stage

    async def __call__(self, lease: WorkerLease) -> StageExecutionResult:
        result = await self._stage.execute(lease)
        if result.status == "blocked":
            return StageExecutionResult(status="blocked", detail=result)
        if result.status in {"completed", "partial"}:
            return StageExecutionResult(status="completed", detail=result)
        raise StageHandlerContractError(
            "Evidence Extraction must return completed, partial or blocked."
        )


class TestPlanningHandler:
    """Adapt Stage 5 planning outcomes to the pipeline execution contract."""

    def __init__(self, stage: TestPlanningStage) -> None:
        if not callable(getattr(stage, "execute", None)):
            raise TypeError("A TestPlanningStage-compatible object is required.")
        self._stage = stage

    async def __call__(self, lease: WorkerLease) -> StageExecutionResult:
        result = await self._stage.execute(lease)
        if result.status == "blocked":
            return StageExecutionResult(status="blocked", detail=result)
        if result.status in {"completed", "partial"}:
            return StageExecutionResult(status="completed", detail=result)
        raise StageHandlerContractError(
            "Test Planning must return completed, partial or blocked."
        )


class BrowserExecutionHandler:
    """Adapt Stage 6 execution outcomes to the frozen pipeline contract."""

    def __init__(self, stage: BrowserExecutionStage) -> None:
        if not callable(getattr(stage, "execute", None)):
            raise TypeError("A BrowserExecutionStage-compatible object is required.")
        self._stage = stage

    async def __call__(self, lease: WorkerLease) -> StageExecutionResult:
        result = await self._stage.execute(lease)
        if result.status == "blocked":
            return StageExecutionResult(status="blocked", detail=result)
        if result.status in {"completed", "partial"}:
            return StageExecutionResult(status="completed", detail=result)
        raise StageHandlerContractError(
            "Browser Execution must return completed, partial or blocked."
        )


class GuideCompositionHandler:
    """Adapt the Stage 7 draft outcome to the frozen pipeline handler contract."""

    def __init__(self, stage: GuideCompositionStage) -> None:
        if not callable(getattr(stage, "execute", None)):
            raise TypeError("A GuideCompositionStage-compatible object is required.")
        self._stage = stage

    async def __call__(self, lease: WorkerLease) -> StageExecutionResult:
        result = await self._stage.execute(lease)
        return StageExecutionResult(status=result.status, detail=result)


class GuideValidationHandler:
    """Adapt Stage 8 validation outcomes to the frozen pipeline handler contract."""

    def __init__(self, stage: GuideValidationStage) -> None:
        if not callable(getattr(stage, "execute", None)):
            raise TypeError("A GuideValidationStage-compatible object is required.")
        self._stage = stage

    async def __call__(self, lease: WorkerLease) -> StageExecutionResult:
        result = await self._stage.execute(lease)
        return StageExecutionResult(status=result.status, detail=result)


class GuidePublicationHandler:
    """Run deterministic Stage 9 publication after Stage 8 has validated the guide.

    The publication stage independently verifies the exact Stage 7/8 records and
    their hashes, then publishes atomically under the current worker lease.
    """

    def __init__(self, stage: GuidePublicationStage) -> None:
        if not callable(getattr(stage, "execute", None)):
            raise TypeError("A GuidePublicationStage-compatible object is required.")
        self._stage = stage

    async def __call__(self, lease: WorkerLease) -> StageExecutionResult:
        result = await self._stage.execute(lease)
        if result.status not in {"completed", "blocked", "failed"}:
            raise StageHandlerContractError(
                "Guide Publication must return completed, blocked or failed."
            )
        return StageExecutionResult(status=result.status, detail=result)


class InvestigationOrchestrator:
    """Execute all nine stages sequentially under one claimed run lease.

    The complete handler registry is checked before the first stage runs. Terminal
    investigation events are appended only after stage work has committed, using
    the existing lease-fenced event function. Application Resolution already
    projects its own needs-review terminal event, so that path is not duplicated.
    """

    def __init__(
        self,
        handlers: Mapping[str, StageHandler],
        *,
        repository: Any | None = None,
    ) -> None:
        if not isinstance(handlers, Mapping):
            raise TypeError("Stage handlers must be supplied as a mapping.")
        unknown = sorted(set(handlers) - set(STAGE_ORDER))
        if unknown:
            raise ValueError("Unknown investigation stage handlers: " + ", ".join(unknown))
        invalid = sorted(name for name, handler in handlers.items() if not callable(handler))
        if invalid:
            raise ValueError("Stage handlers must be callable: " + ", ".join(invalid))
        if repository is not None and not callable(getattr(repository, "fenced_transaction", None)):
            raise ValueError("A lease-fenced repository is required for run lifecycle projection.")
        self._handlers = dict(handlers)
        self._repository = repository

    @property
    def missing_stages(self) -> tuple[str, ...]:
        return tuple(name for name in STAGE_ORDER if name not in self._handlers)

    def assert_ready(self) -> None:
        """Fail before any side effects unless all nine agreed stages are registered."""
        missing = self.missing_stages
        if missing:
            raise PipelineNotReadyError(missing)

    async def __call__(self, lease: WorkerLease) -> InvestigationExecutionResult:
        return await self.run(lease)

    async def run(self, lease: WorkerLease) -> InvestigationExecutionResult:
        if not isinstance(lease, WorkerLease):
            raise TypeError("A valid in-memory worker lease is required.")
        self.assert_ready()

        completed: list[str] = []
        start_ledger()
        for stage_name in STAGE_ORDER:
            halted: InvestigationExecutionResult | None = None
            set_stage(stage_name)
            try:
                result = await self._handlers[stage_name](lease)
                status = getattr(result, "status", None)
                if not isinstance(status, str):
                    raise StageHandlerContractError(
                        f"Stage {stage_name} did not return a string execution status."
                    )

                if stage_name == "application_resolution":
                    if status == "resolved":
                        completed.append(stage_name)
                        continue
                    if status == "needs_review":
                        # Stage 1 atomically wrote investigation.needs_review and
                        # cleared the lease. Do not attempt another fenced write.
                        return InvestigationExecutionResult(
                            status="needs_review",
                            completed_stages=tuple(completed),
                            halted_stage=stage_name,
                            stage_result=result,
                        )
                    raise StageHandlerContractError(
                        "Application Resolution must return resolved or needs_review."
                    )

                if status in {"completed", "skipped"}:
                    completed.append(stage_name)
                    continue
                if status in {"needs_review", "blocked", "failed"}:
                    halted = InvestigationExecutionResult(
                        status=status,
                        completed_stages=tuple(completed),
                        halted_stage=stage_name,
                        stage_result=result,
                    )
                else:
                    raise StageHandlerContractError(
                        f"Stage {stage_name} returned an invalid execution status."
                    )
            except StageHandlerContractError as exc:
                failed = InvestigationExecutionResult(
                    status="failed",
                    completed_stages=tuple(completed),
                    halted_stage=stage_name,
                    stage_result=StageExecutionResult(
                        status="failed",
                        detail={"reason_code": self._safe_reason_code(exc)},
                    ),
                )
                self._finalize_run(lease, failed)
                raise
            except Exception as exc:
                failed = InvestigationExecutionResult(
                    status="failed",
                    completed_stages=tuple(completed),
                    halted_stage=stage_name,
                    stage_result=StageExecutionResult(
                        status="failed",
                        detail={"reason_code": self._safe_reason_code(exc)},
                    ),
                )
                self._finalize_run(lease, failed)
                return failed

            if halted is not None:
                self._finalize_run(lease, halted)
                return halted

        completed_result = InvestigationExecutionResult(
            status="completed",
            completed_stages=tuple(completed),
        )
        self._finalize_run(lease, completed_result)
        return completed_result

    @staticmethod
    def _safe_reason_code(value: Any) -> str:
        candidates = [value, getattr(value, "detail", None)]
        candidate = None
        for item in candidates:
            if isinstance(item, Mapping):
                candidate = item.get("reason_code") or item.get("reason")
            else:
                candidate = getattr(item, "reason_code", None) or getattr(item, "reason", None)
            if isinstance(candidate, str) and candidate.strip():
                break
            candidate = None
        if candidate is None:
            candidate = type(value).__name__
        return "".join(
            character for character in candidate.casefold()
            if character.isalnum() or character in {"_", "-"}
        )[:96] or "stage_execution_failed"

    def _finalize_run(
        self,
        lease: WorkerLease,
        result: InvestigationExecutionResult,
    ) -> None:
        if self._repository is None:
            return

        event_type = {
            "completed": "investigation.completed",
            "blocked": "investigation.partial",
            "failed": "investigation.failed",
            "needs_review": "investigation.needs_review",
        }.get(result.status)
        if event_type is None:
            raise StageHandlerContractError("The investigation terminal status is invalid.")

        trace_row = None
        now = datetime.now(timezone.utc)
        with self._repository.fenced_transaction(lease) as connection:
            trace_row = connection.execute(
                """
                SELECT trace_id FROM private.oauth_investigation_events
                WHERE run_id=%s ORDER BY sequence_number LIMIT 1
                """,
                (lease.run_id,),
            ).fetchone()
            if not isinstance(trace_row, (tuple, list)) or len(trace_row) != 1:
                raise RuntimeError("Investigation trace context is unavailable.")

            payload: dict[str, Any] = {
                "completed_stages": list(result.completed_stages),
                "stage_count": len(result.completed_stages),
            }
            if result.halted_stage:
                payload["stage_name"] = result.halted_stage
                payload["reason_code"] = self._safe_reason_code(result.stage_result)
            ledger = current_ledger()
            if ledger is not None and ledger.by_stage:
                payload["usage"] = ledger.summary()

            event = {
                "event_id": str(uuid4()),
                "event_version": "1.0",
                "event_type": event_type,
                "event_timestamp": _timestamp(now),
                "run_id": str(lease.run_id),
                "trace_id": str(trace_row[0]),
                "stage_run_id": None,
                "parent_event_id": None,
                "sequence_number": 1,
                "producer": {
                    "producer_type": "orchestrator",
                    "producer_name": "investigation_orchestrator",
                    "producer_version": "1.0",
                },
                "payload": payload,
                "artifact_refs": [],
                "error": None,
                "metadata": {
                    "idempotency_key": f"investigation-terminal:{lease.run_id}:{event_type}"
                },
            }
            _append_event(connection, lease, event)


def build_investigation_orchestrator(
    repository: Any,
    *,
    later_stage_handlers: Mapping[str, StageHandler] | None = None,
    identity_verifier: Callable[[dict[str, Any]], VerifiedApplicationIdentity | None] | None = None,
    fetcher: Callable[..., Any] | None = None,
    composio_api_key: str | None = None,
    composio_client: ComposioManagedOAuthClient | None = None,
    evidence_client: Any | None = None,
    browser_executor_factory: Callable[..., Any] | None = None,
    guide_composer: Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
    specialized_agent_client: Any | None = None,
    documentation_searcher: Any | None = None,
) -> InvestigationOrchestrator:
    """Build the canonical registry with the approved stage implementations.

    Stages 1–6 are registered by the canonical builder. Stages 7–8 are registered
    together only when a composer is injected. Stage 9 automatically publishes
    only the exact guide accepted by Stage 8, with independent provenance checks.
    """
    stage_options: dict[str, Any] = {
        "identity_verifier": identity_verifier,
        "agent_client": specialized_agent_client,
    }
    if fetcher is not None:
        stage_options["fetcher"] = fetcher
    stage = ApplicationResolutionStage(repository, **stage_options)

    documentation_options: dict[str, Any] = {
        "agent_client": specialized_agent_client,
        "searcher": documentation_searcher,
    }
    if fetcher is not None:
        documentation_options["fetcher"] = fetcher
    documentation_stage = DocumentationDiscoveryStage(repository, **documentation_options)

    managed_options: dict[str, Any] = {"api_key": composio_api_key}
    if composio_client is not None:
        managed_options["client"] = composio_client
    managed_oauth_stage = ComposioManagedOAuthLookupStage(repository, **managed_options)

    evidence_extraction_stage = EvidenceExtractionStage(repository, client=evidence_client)
    test_planning_stage = TestPlanningStage(
        repository, agent_client=specialized_agent_client
    )

    browser_options: dict[str, Any] = {}
    if browser_executor_factory is not None:
        browser_options["executor_factory"] = browser_executor_factory
    browser_execution_stage = BrowserExecutionStage(repository, **browser_options)

    handlers: dict[str, StageHandler] = {
        "application_resolution": ApplicationResolutionHandler(stage),
        "documentation_discovery": documentation_stage,
        "managed_oauth_lookup": ManagedOAuthLookupHandler(managed_oauth_stage),
        "evidence_extraction": EvidenceExtractionHandler(evidence_extraction_stage),
        "test_planning": TestPlanningHandler(test_planning_stage),
        "browser_execution": BrowserExecutionHandler(browser_execution_stage),
    }
    if guide_composer is not None:
        handlers["guide_composition"] = GuideCompositionHandler(
            GuideCompositionStage(repository, composer=guide_composer)
        )
        handlers["guide_validation"] = GuideValidationHandler(
            GuideValidationStage(repository)
        )
    handlers["guide_publication"] = GuidePublicationHandler(GuidePublicationStage(repository))
    if later_stage_handlers:
        reserved_names = {
            "application_resolution", "documentation_discovery", "managed_oauth_lookup",
            "evidence_extraction", "test_planning", "browser_execution",
        }
        if guide_composer is not None:
            reserved_names.update({"guide_composition", "guide_validation"})
        reserved_names.add("guide_publication")
        reserved = set(later_stage_handlers) & reserved_names
        if reserved:
            raise ValueError(
                "Canonical stage handlers cannot be overridden: "
                + ", ".join(sorted(reserved))
            )
        handlers.update(later_stage_handlers)

    lifecycle_repository = (
        repository
        if callable(getattr(repository, "fenced_transaction", None))
        else None
    )
    return InvestigationOrchestrator(handlers, repository=lifecycle_repository)
