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
    run_id: UUID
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
    investigation_id: UUID
    run_id: UUID
    stage_run_id: UUID | None = None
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
    investigation_id: UUID
    run_id: UUID
    stage_run_id: UUID
    claim_key: str | None = None
    claim_text: str = Field(min_length=1)
    contradiction_group: str | None = None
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
    investigation_id: UUID
    run_id: UUID
    stage_run_id: UUID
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
        unusable = [
            stage.stage_name for stage in self.stages
            if stage.status != "completed"
        ]
        if unusable:
            raise ValueError("upstream stages are not usable: " + ", ".join(sorted(unusable)))

        for stage_name, contract_version, status_field, allowed_statuses in (
            ("evidence_extraction", "evidence_extraction.output.v1", "extraction_status", {"completed", "partial", "blocked"}),
            ("test_planning", "test_planning.output.v1", "planning_status", {"completed", "partial", "blocked"}),
            ("browser_execution", "browser_execution.output.v1", "execution_status", {"completed", "partial", "blocked"}),
        ):
            output = stages_by_name[stage_name].output_json
            if output.get("contract_version") != contract_version:
                raise ValueError(f"{stage_name} contract version is invalid")
            if output.get(status_field) not in allowed_statuses:
                raise ValueError(f"{stage_name} status is invalid")

        for stage in self.stages:
            if stage.run_id != self.run_id:
                raise ValueError(f"{stage.stage_name} belongs to a different investigation run")
        for record in [*self.sources, *self.claims, *self.tests]:
            if record.investigation_id != self.investigation_id or record.run_id != self.run_id:
                raise ValueError("normalized source/evidence/test record belongs to a different investigation or run")

        for source in self.sources:
            owning_stage = stages_by_name.get(source.stage_name)
            if owning_stage is None or source.stage_run_id != owning_stage.stage_run_id:
                raise ValueError(f"source {source.id} is not owned by the selected upstream stage")
        evidence_stage_id = stages_by_name["evidence_extraction"].stage_run_id
        if any(claim.stage_run_id != evidence_stage_id for claim in self.claims):
            raise ValueError("evidence claim is not owned by the selected evidence_extraction stage")

        resolution_output = stages_by_name["application_resolution"].output_json
        if (
            resolution_output.get("contract_version") != "application_resolution.output.v1"
            or resolution_output.get("resolution_status") != "resolved"
            or resolution_output.get("application_id") != str(self.application.application_id)
        ):
            raise ValueError("application_resolution identity does not match the investigation")
        canonical = resolution_output.get("canonical_application")
        if (
            not isinstance(canonical, dict)
            or canonical.get("canonical_name") != self.application.canonical_name
            or canonical.get("canonical_domain") != self.application.canonical_domain
            or canonical.get("website_url") != self.application.website_url
            or canonical.get("developer_url") != self.application.developer_url
        ):
            raise ValueError("application_resolution canonical identity is inconsistent")

        for stage_name, contract_version, status_field, allowed_statuses in (
            ("documentation_discovery", "documentation_discovery.output.v1", "discovery_status", {"completed", "partial"}),
            ("managed_oauth_lookup", "managed_oauth_lookup.output.v1", "lookup_status", {"supported", "unsupported", "ambiguous", "unavailable"}),
        ):
            output = stages_by_name[stage_name].output_json
            if output.get("contract_version") != contract_version:
                raise ValueError(f"{stage_name} contract version is invalid")
            if output.get(status_field) not in allowed_statuses:
                raise ValueError(f"{stage_name} status is invalid")
            app = output.get("application")
            if (
                not isinstance(app, dict)
                or app.get("application_id") != str(self.application.application_id)
                or app.get("canonical_name") != self.application.canonical_name
                or app.get("canonical_domain") != self.application.canonical_domain
            ):
                raise ValueError(f"{stage_name} application identity does not match the investigation")

        source_by_id = {str(source.id): source for source in self.sources}
        if len(source_by_id) != len(self.sources):
            raise ValueError("duplicate source record id")
        for stage_name in ("documentation_discovery", "managed_oauth_lookup"):
            _reconcile_source_stage_output(
                stages_by_name[stage_name],
                source_by_id,
                self.sources,
            )
        claim_by_id = {str(claim.id): claim for claim in self.claims}
        if len(claim_by_id) != len(self.claims):
            raise ValueError("duplicate evidence claim id")
        test_by_id = {str(test.id): test for test in self.tests}
        if len(test_by_id) != len(self.tests):
            raise ValueError("duplicate test run id")

        _reconcile_stage_claims(stages_by_name["evidence_extraction"].output_json, claim_by_id)
        _reconcile_stage_tests(
            stages_by_name["test_planning"].output_json,
            stages_by_name["browser_execution"].output_json,
            test_by_id,
            claim_by_id,
        )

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

        planning_stage_id = stages_by_name["test_planning"].stage_run_id
        for test in self.tests:
            if test.stage_run_id != planning_stage_id:
                raise ValueError(f"test {test.id} is not owned by the selected test_planning stage")
            if test.status == "running":
                raise ValueError(f"test {test.id} is still running; Stage 6 must reach a terminal result before composition")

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


def _reconcile_source_stage_output(
    stage: UpstreamStage,
    source_by_id: dict[str, GuideSourceRecord],
    sources: list[GuideSourceRecord],
) -> None:
    """Ensure Stage 2/3 output source references match the selected persisted rows."""
    output_sources = stage.output_json.get("sources")
    if not isinstance(output_sources, list):
        raise ValueError(f"{stage.stage_name} source list is invalid")
    expected_ids = {
        str(source.id) for source in sources
        if source.stage_name == stage.stage_name and source.stage_run_id == stage.stage_run_id
    }
    observed_ids: set[str] = set()
    for item in output_sources:
        if not isinstance(item, dict):
            raise ValueError(f"{stage.stage_name} source reference is invalid")
        source_id = item.get("source_id")
        if not isinstance(source_id, str) or source_id not in source_by_id:
            raise ValueError(f"{stage.stage_name} references an unknown persisted source")
        source = source_by_id[source_id]
        if (
            source.stage_name != stage.stage_name
            or source.stage_run_id != stage.stage_run_id
            or item.get("url") != source.source_url
            or item.get("title") != source.title
            or item.get("authority") != source.source_authority
            or item.get("retrieval_status") != source.retrieval_status
            or item.get("content_hash") != source.content_hash
        ):
            raise ValueError(f"{stage.stage_name} source does not match its persisted record")
        if (
            stage.stage_name == "documentation_discovery"
            and item.get("canonical_url") != source.canonical_url
        ):
            raise ValueError("documentation_discovery canonical source URL is inconsistent")
        observed_ids.add(source_id)
    if observed_ids != expected_ids:
        raise ValueError(f"{stage.stage_name} source records do not match its persisted output")


def _quote_is_present(quote: str, excerpt: str) -> bool:
    """Match the same whitespace-normalized quotation rule as Stage 4."""
    return " ".join(quote.split()) in " ".join(excerpt.split())


def map_managed_oauth(stage: UpstreamStage) -> dict[str, Any]:
    """Map the actual Stage 3 contract to the frozen Guide JSON vocabulary.

    Stage 3 uses "unsupported" for two different cases: no identity-matched
    toolkit, or a matched toolkit without OAuth2. The presence of a validated
    toolkit object distinguishes those cases. Ambiguity never becomes a
    positive or negative compatibility claim.
    """
    if stage.stage_name != "managed_oauth_lookup":
        raise ValueError("managed OAuth mapping requires the Stage 3 artifact")
    output = stage.output_json
    if output.get("contract_version") != "managed_oauth_lookup.output.v1":
        return {
            "lookup_status": "error",
            "availability": "unknown",
            "toolkit_slug": None,
            "toolkit_name": None,
            "auth_scheme": None,
            "custom_oauth_app_required": "unknown",
            "scenario_compatibility": "unknown",
            "configuration_reference": None,
            "limitations": ["Managed OAuth lookup output is missing or has an unsupported contract version."],
        }

    raw_status = output.get("lookup_status")
    stage_failed = stage.status in {"blocked", "failed"}
    toolkit = output.get("toolkit")
    toolkit = toolkit if isinstance(toolkit, dict) and not stage_failed else None
    schemes = toolkit.get("managed_auth_schemes") if toolkit else []
    schemes = schemes if isinstance(schemes, list) else []
    oauth2 = any(isinstance(value, str) and value.lower() == "oauth2" for value in schemes)

    if stage_failed:
        lookup_status = "error"
    elif raw_status == "ambiguous":
        lookup_status = "partial"
    elif raw_status == "unsupported" and toolkit is None:
        lookup_status = "not_found"
    elif raw_status in {"supported", "unsupported"} and toolkit is not None:
        lookup_status = "found"
    else:
        lookup_status = "error"

    if lookup_status == "found" and oauth2:
        availability = "available"
    elif lookup_status == "found":
        availability = "unavailable"
    elif lookup_status == "not_found":
        availability = "unavailable"
    else:
        availability = "unknown"

    provider_setup = None if stage_failed else output.get("provider_side_oauth_setup_required")
    if provider_setup is True:
        custom_required = "required"
    elif provider_setup is False:
        custom_required = "not_required"
    else:
        custom_required = "unknown"

    limitations = output.get("limitations")
    if not isinstance(limitations, list) or any(not isinstance(item, str) for item in limitations):
        limitations = ["Managed OAuth lookup returned malformed limitations."]
    if lookup_status == "not_found" and not limitations:
        limitations = [
            "No identity-matched Composio toolkit was found; this does not establish whether the provider supports OAuth."
        ]
    elif lookup_status in {"partial", "error"} and not limitations:
        limitations = ["Managed OAuth availability could not be conclusively established."]

    return {
        "lookup_status": lookup_status,
        "availability": availability,
        "toolkit_slug": toolkit.get("slug") if toolkit and isinstance(toolkit.get("slug"), str) else None,
        "toolkit_name": toolkit.get("name") if toolkit and isinstance(toolkit.get("name"), str) else None,
        "auth_scheme": "oauth2" if oauth2 else None,
        "custom_oauth_app_required": custom_required,
        "scenario_compatibility": "unknown",
        "configuration_reference": None,
        "limitations": limitations,
    }



def _reconcile_stage_claims(
    evidence_output: dict[str, Any],
    claims_by_id: dict[str, EvidenceClaimRecord],
) -> None:
    raw_claims = evidence_output.get("claims")
    if not isinstance(raw_claims, list):
        raise ValueError("evidence_extraction claims must be an array")
    stage_claims: dict[str, dict[str, Any]] = {}
    for item in raw_claims:
        if not isinstance(item, dict) or not isinstance(item.get("claim_id"), str):
            raise ValueError("evidence_extraction contains a malformed persisted claim")
        claim_id = item["claim_id"]
        if claim_id in stage_claims:
            raise ValueError("evidence_extraction contains duplicate claim ids")
        stage_claims[claim_id] = item
    if set(stage_claims) != set(claims_by_id):
        raise ValueError("evidence_extraction claims do not reconcile with normalized claim rows")
    for claim_id, claim in claims_by_id.items():
        item = stage_claims[claim_id]
        if any(item.get(key) != getattr(claim, key) for key in (
            "claim_key", "claim_text", "contradiction_group",
            "evidence_level", "confidence", "verification"
        )):
            raise ValueError(f"claim {claim_id} differs between stage output and normalized row")
        if any(
            item.get(key) != claim.metadata.get(key)
            for key in ("claim_type", "evidence_status")
        ):
            raise ValueError(f"claim {claim_id} metadata differs between stage output and normalized row")
        refs = item.get("source_refs")
        if not isinstance(refs, list) or len(refs) != len(claim.source_refs):
            raise ValueError(f"claim {claim_id} source references do not reconcile")
        for raw, persisted in zip(refs, claim.source_refs, strict=True):
            for key in ("source_id", "source_url", "source_title", "content_hash", "quote", "location", "support_type"):
                expected = getattr(persisted, key)
                if raw.get(key) != (str(expected) if key == "source_id" and expected is not None else expected):
                    raise ValueError(f"claim {claim_id} source reference differs from normalized row")


def _reconcile_stage_tests(
    planning_output: dict[str, Any],
    browser_output: dict[str, Any],
    tests_by_id: dict[str, BrowserTestRecord],
    claims_by_id: dict[str, EvidenceClaimRecord],
) -> None:
    raw_plans = planning_output.get("tests")
    if not isinstance(raw_plans, list):
        raise ValueError("test_planning tests must be an array")
    plans: dict[str, dict[str, Any]] = {}
    for item in raw_plans:
        if not isinstance(item, dict) or not isinstance(item.get("test_run_id"), str):
            raise ValueError("test_planning contains a malformed test plan")
        key = item["test_run_id"]
        if key in plans:
            raise ValueError("test_planning contains duplicate test run ids")
        plans[key] = item
    if set(plans) != set(tests_by_id):
        raise ValueError("test_planning plans do not reconcile with normalized test rows")
    for key, test in tests_by_id.items():
        item = plans[key]
        if item.get("test_name") != test.test_name or item.get("test_type") != test.test_type or item.get("plan") != test.test_plan:
            raise ValueError(f"test {key} differs between plan output and normalized row")
        plan = item.get("plan")
        if not isinstance(plan, dict):
            raise ValueError(f"test {key} plan is not an object")
        refs = plan.get("source_claim_ids", [])
        if not isinstance(refs, list) or any(not isinstance(ref, str) or ref not in claims_by_id for ref in refs):
            raise ValueError(f"test {key} references an unknown evidence claim")

    raw_results = browser_output.get("tests")
    if not isinstance(raw_results, list):
        raise ValueError("browser_execution tests must be an array")
    seen: set[str] = set()
    for item in raw_results:
        if not isinstance(item, dict) or not isinstance(item.get("test_run_id"), str):
            raise ValueError("browser_execution contains a malformed test result")
        key = item["test_run_id"]
        if key in seen:
            raise ValueError("browser_execution contains duplicate test results")
        seen.add(key)
        test = tests_by_id.get(key)
        if test is None:
            raise ValueError(f"browser_execution result {key} has no normalized test row")
        if (
            item.get("status") != test.status
            or item.get("test_name") != test.test_name
            or item.get("test_type") != test.test_type
            or item.get("execution_result") != test.execution_result
            or item.get("assertions") != test.assertions
            or item.get("artifacts") != test.artifacts
            or item.get("browser_metadata") != test.browser_metadata
        ):
            raise ValueError(f"browser_execution result {key} differs from normalized test row")
    required_results = {
        key for key, test in tests_by_id.items()
        if test.status in {"completed", "failed", "skipped"}
    }
    if not required_results.issubset(seen):
        raise ValueError("browser_execution omits a terminal test result")


GUIDE_ROOT_PROPERTIES = (
    "schema_version", "application", "scenario", "managed_auth", "overview",
    "readiness", "estimates", "prerequisites", "oauth_configuration",
    "setup_steps", "approval", "blockers", "agent_vs_human", "testing",
    "sources", "evidence_summary", "limitations", "metadata",
)


def apply_frozen_guide_schema_rules(schema: dict[str, Any]) -> dict[str, Any]:
    """Apply the user's frozen root-only strictness decision to the supplied schema.

    The supplied baseline artifact predates the final root additionalProperties
    decision. This function makes that one approved correction without closing
    any nested object (notably evidence_summary[].applicability).
    """
    import copy

    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError("Guide JSON Schema root must be an object")
    result = copy.deepcopy(schema)
    properties = result.get("properties")
    required = result.get("required")
    if not isinstance(properties, dict) or set(properties) != set(GUIDE_ROOT_PROPERTIES) or len(properties) != len(GUIDE_ROOT_PROPERTIES):
        raise ValueError("Guide JSON Schema root properties do not match frozen v1.0 contract")
    if not isinstance(required, list) or set(required) != set(GUIDE_ROOT_PROPERTIES) or len(required) != len(GUIDE_ROOT_PROPERTIES):
        raise ValueError("Guide JSON Schema required properties do not match frozen v1.0 contract")
    result["additionalProperties"] = False
    applicability = (
        properties.get("evidence_summary", {})
        .get("items", {})
        .get("properties", {})
        .get("applicability")
    )
    if applicability != {"type": "object"}:
        raise ValueError("Guide JSON Schema applicability must remain an open object")
    return result
