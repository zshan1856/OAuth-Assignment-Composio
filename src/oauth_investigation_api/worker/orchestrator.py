"""Ordered orchestration for the frozen nine-stage investigation pipeline.

The orchestrator deliberately refuses to start until every agreed stage handler
is registered. This prevents a partially implemented pipeline from claiming a
run, completing Application Resolution, and then leaving the run stranded.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping

from .application_resolution import (
    ApplicationResolutionStage,
    ResolutionExecution,
    VerifiedApplicationIdentity,
)
from .documentation_discovery import DocumentationDiscoveryStage
from .managed_oauth_lookup import ComposioManagedOAuthLookupStage
from .evidence_extraction import EvidenceExtractionStage
from .test_planning import TestPlanningStage
from .browser_execution import BrowserExecutionStage
from .guide_composition_stage import GuideCompositionStage
from .guide_validation_stage import GuideValidationStage
from .guide_publication_stage import GuidePublicationStage
from .lease import WorkerLease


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
        # supported/unsupported/ambiguous/unavailable are lookup outcomes.
        # The attempt itself completed and its full result is persisted by Stage 3.
        result = await self._stage.execute(lease)
        return StageExecutionResult(status="completed", detail=result)


class EvidenceExtractionHandler:
    """Adapt evidence quality outcomes to the pipeline execution contract.

    A partial extraction is still a successfully executed stage. Only a blocked
    extraction halts the pipeline; its coverage and limitations remain in the
    persisted Stage 4 output for later stages.
    """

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
    """Adapt Stage 5 planning outcomes to the pipeline execution contract.

    A partial plan is a successfully completed planning stage: its coverage gaps
    and limitations are explicit in the persisted output. Only a blocked plan
    halts the pipeline. Planned tests are not executed here.
    """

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
    """Adapt Stage 8 validation outcomes to the frozen pipeline contract."""

    def __init__(self, stage: GuideValidationStage) -> None:
        if not callable(getattr(stage, "execute", None)):
            raise TypeError("A GuideValidationStage-compatible object is required.")
        self._stage = stage

    async def __call__(self, lease: WorkerLease) -> StageExecutionResult:
        result = await self._stage.execute(lease)
        return StageExecutionResult(status=result.status, detail=result)


class GuidePublicationHandler:
    """Adapt Stage 9 publication outcomes to the frozen pipeline contract."""

    def __init__(self, stage: GuidePublicationStage) -> None:
        if not callable(getattr(stage, "execute", None)):
            raise TypeError("A GuidePublicationStage-compatible object is required.")
        self._stage = stage

    async def __call__(self, lease: WorkerLease) -> StageExecutionResult:
        result = await self._stage.execute(lease)
        return StageExecutionResult(status=result.status, detail=result)


class InvestigationOrchestrator:
    """Execute the nine frozen stages sequentially under one claimed run lease.

    The complete handler registry is checked before the first stage runs. Human
    review and other non-completed outcomes halt the pipeline without invoking
    later stages. The orchestrator does not claim leases, write run-terminal
    events, or change database contracts; stage handlers own their persisted
    outputs and lifecycle events.
    """

    def __init__(self, handlers: Mapping[str, StageHandler]) -> None:
        if not isinstance(handlers, Mapping):
            raise TypeError("Stage handlers must be supplied as a mapping.")
        unknown = sorted(set(handlers) - set(STAGE_ORDER))
        if unknown:
            raise ValueError("Unknown investigation stage handlers: " + ", ".join(unknown))
        invalid = sorted(name for name, handler in handlers.items() if not callable(handler))
        if invalid:
            raise ValueError("Stage handlers must be callable: " + ", ".join(invalid))
        self._handlers = dict(handlers)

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
        for stage_name in STAGE_ORDER:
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
                return InvestigationExecutionResult(
                    status=status,
                    completed_stages=tuple(completed),
                    halted_stage=stage_name,
                    stage_result=result,
                )
            raise StageHandlerContractError(
                f"Stage {stage_name} returned an invalid execution status."
            )

        return InvestigationExecutionResult(
            status="completed",
            completed_stages=tuple(completed),
        )


def build_investigation_orchestrator(
    repository: Any,
    *,
    later_stage_handlers: Mapping[str, StageHandler] | None = None,
    identity_verifier: Callable[[dict[str, Any]], VerifiedApplicationIdentity | None] | None = None,
    fetcher: Callable[..., Any] | None = None,
    composio_api_key: str | None = None,
    evidence_client: Any | None = None,
    guide_composer: Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
    guide_publication_enabled: bool = False,
) -> InvestigationOrchestrator:
    """Build the canonical registry with the approved Stage 1 implementation.

    Application Resolution, Documentation Discovery, Managed OAuth Lookup,
    Evidence Extraction, Test Planning and Browser Execution are registered by
    the canonical builder. Stages 7 and 8 are registered together only when a
    composer is explicitly injected; Stage 9 is registered only when explicitly enabled. The default registry is
    intentionally incomplete and cannot start a run.
    """
    stage_options: dict[str, Any] = {"identity_verifier": identity_verifier}
    if fetcher is not None:
        stage_options["fetcher"] = fetcher
    stage = ApplicationResolutionStage(repository, **stage_options)
    documentation_options: dict[str, Any] = {}
    if fetcher is not None:
        documentation_options["fetcher"] = fetcher
    documentation_stage = DocumentationDiscoveryStage(repository, **documentation_options)
    managed_oauth_stage = ComposioManagedOAuthLookupStage(
        repository,
        api_key=composio_api_key,
    )
    evidence_extraction_stage = EvidenceExtractionStage(
        repository,
        client=evidence_client,
    )
    test_planning_stage = TestPlanningStage(repository)
    browser_execution_stage = BrowserExecutionStage(repository)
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
    if guide_publication_enabled:
        handlers["guide_publication"] = GuidePublicationHandler(
            GuidePublicationStage(repository)
        )
    if later_stage_handlers:
        reserved_names = {
            "application_resolution", "documentation_discovery", "managed_oauth_lookup",
            "evidence_extraction", "test_planning", "browser_execution"
        }
        if guide_composer is not None:
            reserved_names.update({"guide_composition", "guide_validation"})
        if guide_publication_enabled:
            reserved_names.add("guide_publication")
        reserved = set(later_stage_handlers) & reserved_names
        if reserved:
            raise ValueError(
                "Canonical stage handlers cannot be overridden: "
                + ", ".join(sorted(reserved))
            )
        handlers.update(later_stage_handlers)
    return InvestigationOrchestrator(handlers)
