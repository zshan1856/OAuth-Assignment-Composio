"""Typed, read-only input contract for Stage 7 Guide Composition.

This module deliberately does not call an LLM or persist a guide. It validates the
normalized records and upstream stage references that a later composer consumes.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ApplicationIdentity(ContractModel):
    application_id: UUID
    canonical_name: str = Field(min_length=1)
    canonical_domain: str = Field(min_length=1)
    website_url: str | None = None
    developer_url: str | None = None
    composio_toolkit_slug: str | None = None


class UpstreamStage(ContractModel):
    stage_name: Literal[
        "application_resolution",
        "documentation_discovery",
        "managed_oauth_lookup",
        "evidence_extraction",
        "test_planning",
        "browser_execution",
    ]
    stage_run_id: UUID
    attempt_number: int = Field(ge=1)
    status: Literal["completed", "needs_review", "blocked", "failed", "skipped"]
    output_json: dict[str, Any] = Field(default_factory=dict)


class GuideSourceRecord(ContractModel):
    id: UUID
    stage_name: str
    source_url: str = Field(min_length=1)
    canonical_url: str | None = None
    title: str | None = None
    source_authority: Literal["official", "third_party", "community", "unknown"]
    retrieval_status: Literal[
        "discovered", "retrieved", "partially_retrieved",
        "inaccessible", "failed", "invalid"
    ]
    retrieved_at: datetime | None = None
    content_hash: str | None = None
    content_excerpt: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvidenceReference(ContractModel):
    source_id: UUID
    source_url: str = Field(min_length=1)
    source_title: str | None = None
    content_hash: str | None = None
    quote: str = Field(min_length=1)
    location: str | None = None
    support_type: str | None = None


class EvidenceClaimRecord(ContractModel):
    id: UUID
    claim_key: str | None = None
    claim_text: str = Field(min_length=1)
    evidence_level: Literal[
        "confirmed_through_testing", "official_documentation", "inferred", "unknown"
    ]
    confidence: Literal["high", "medium", "low"]
    verification: Literal[
        "verified", "not_verified", "partially_verified", "conflicting", "not_applicable"
    ]
    source_refs: list[EvidenceReference] = Field(default_factory=list)
    test_run_id: UUID | None = None
    observed_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class BrowserTestRecord(ContractModel):
    id: UUID
    stage_run_id: UUID | None = None
    test_name: str = Field(min_length=1)
    test_type: str = Field(min_length=1)
    status: Literal["planned", "running", "completed", "failed", "skipped"]
    test_plan: dict[str, Any]
    execution_result: dict[str, Any]
    assertions: list[dict[str, Any]] = Field(default_factory=list)
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    browser_metadata: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime | None = None
    completed_at: datetime | None = None


class GuideCompositionInput(ContractModel):
    """Trusted snapshot assembled by the repository, not by the language model."""

    investigation_id: UUID
    run_id: UUID
    application: ApplicationIdentity
    scenario_input: dict[str, Any] = Field(default_factory=dict)
    stages: list[UpstreamStage]
    sources: list[GuideSourceRecord]
    claims: list[EvidenceClaimRecord]
    tests: list[BrowserTestRecord]

    @model_validator(mode="after")
    def reconcile_references(self) -> "GuideCompositionInput":
        stages_by_name: dict[str, UpstreamStage] = {}
        for stage in self.stages:
            if stage.stage_name in stages_by_name:
                raise ValueError(f"duplicate upstream stage: {stage.stage_name}")
            stages_by_name[stage.stage_name] = stage

        required = {"application_resolution", "documentation_discovery",
                    "managed_oauth_lookup", "evidence_extraction",
                    "test_planning", "browser_execution"}
        missing = required - set(stages_by_name)
        if missing:
            raise ValueError("missing upstream stages: " + ", ".join(sorted(missing)))

        source_by_id = {str(source.id): source for source in self.sources}
        if len(source_by_id) != len(self.sources):
            raise ValueError("duplicate source record id")
        claim_by_id = {str(claim.id): claim for claim in self.claims}
        if len(claim_by_id) != len(self.claims):
            raise ValueError("duplicate evidence claim id")
        test_by_id = {str(test.id): test for test in self.tests}
        if len(test_by_id) != len(self.tests):
            raise ValueError("duplicate test run id")

        for claim in self.claims:
            if claim.test_run_id is not None and str(claim.test_run_id) not in test_by_id:
                raise ValueError(f"claim {claim.id} references a missing test run")
            for reference in claim.source_refs:
                source = source_by_id.get(str(reference.source_id))
                if source is None:
                    raise ValueError(f"claim {claim.id} references a missing source")
                if reference.source_url != source.source_url:
                    raise ValueError(f"claim {claim.id} source URL does not match persisted source")
                if reference.content_hash != source.content_hash:
                    raise ValueError(f"claim {claim.id} source hash does not match persisted source")
                if source.source_authority != "official" or source.retrieval_status != "retrieved":
                    raise ValueError(f"claim {claim.id} references a source that is not usable official evidence")
                if not source.content_excerpt or not _quote_is_present(reference.quote, source.content_excerpt):
                    raise ValueError(f"claim {claim.id} quotation is not present in persisted source excerpt")

        for test in self.tests:
            if test.stage_run_id is not None:
                planning = stages_by_name["test_planning"]
                if test.stage_run_id != planning.stage_run_id:
                    raise ValueError(f"test {test.id} is not owned by the selected test_planning stage")

        for stage_name in ("evidence_extraction", "test_planning", "browser_execution"):
            output = stages_by_name[stage_name].output_json
            if output.get("application") is not None:
                app = output["application"]
                if not isinstance(app, dict):
                    raise ValueError(f"{stage_name} application payload is invalid")
                if app.get("application_id") != str(self.application.application_id):
                    raise ValueError(f"{stage_name} application id does not match investigation")
                if app.get("canonical_name") != self.application.canonical_name:
                    raise ValueError(f"{stage_name} canonical name does not match application")
                if app.get("canonical_domain") != self.application.canonical_domain:
                    raise ValueError(f"{stage_name} canonical domain does not match application")

        planning_output = stages_by_name["test_planning"].output_json
        planning_ref = planning_output.get("evidence_extraction")
        evidence_stage = stages_by_name["evidence_extraction"]
        if not isinstance(planning_ref, dict):
            raise ValueError("test_planning evidence_extraction reference is missing")
        if planning_ref.get("stage_run_id") != str(evidence_stage.stage_run_id):
            raise ValueError("test_planning points to a different evidence_extraction stage")
        if planning_ref.get("contract_version") != "evidence_extraction.output.v1":
            raise ValueError("test_planning evidence contract version is invalid")

        browser_output = stages_by_name["browser_execution"].output_json
        browser_ref = browser_output.get("test_planning")
        planning_stage = stages_by_name["test_planning"]
        if not isinstance(browser_ref, dict):
            raise ValueError("browser_execution test_planning reference is missing")
        if browser_ref.get("stage_run_id") not in (None, str(planning_stage.stage_run_id)):
            raise ValueError("browser_execution points to a different test_planning stage")
        if browser_ref.get("contract_version") != "test_planning.output.v1":
            raise ValueError("browser_execution test_planning contract version is invalid")

        return self


def _quote_is_present(quote: str, excerpt: str) -> bool:
    """Match the same whitespace-normalized quotation rule as Stage 4."""
    return " ".join(quote.split()) in " ".join(excerpt.split())
