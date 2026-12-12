"""Versioned contracts and trust-boundary validation for the five OAuth agents.

The agents return proposals only. Stage services remain authoritative for identity,
source retrieval, evidence persistence, test safety and guide publication.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class AgentEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    contract_version: str
    agent_name: str
    status: Literal["completed", "partial", "needs_review", "refused"]
    result: dict[str, Any]
    limitations: list[str] = Field(default_factory=list)
    review_questions: list[str] = Field(default_factory=list)


class ApplicationResolutionProposal(BaseModel):
    """Candidate interpretation; never an identity verification."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    selected_candidate_id: str | None
    candidate_rationales: list[dict[str, str]] = Field(default_factory=list)
    ambiguity: Literal["none", "low", "high", "unknown"]
    scenario_interpretation: str | None = None


class DocumentationResearchAssessment(BaseModel):
    """Relevance assessment limited to already retrieved official sources."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_assessments: list[dict[str, str]] = Field(default_factory=list)
    coverage_gaps: list[str] = Field(default_factory=list)
    research_questions: list[str] = Field(default_factory=list)


class TestProposal(BaseModel):
    """A proposed check; policy validation must still approve its execution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    objective: str = Field(min_length=1, max_length=500)
    rationale: str = Field(min_length=1, max_length=1000)
    source_claim_ids: list[str] = Field(default_factory=list)
    suggested_execution_mode: Literal[
        "read_only_browser", "human_review", "human_research_followup"
    ]
    expected_observation: str = Field(min_length=1, max_length=1000)


class TestPlanningProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    proposals: list[TestProposal] = Field(default_factory=list)
    omitted_checks: list[str] = Field(default_factory=list)


def validate_agent_envelope(
    raw: Any,
    *,
    contract_version: str,
    agent_name: str,
) -> AgentEnvelope:
    """Reject malformed, cross-agent, or wrong-version model responses."""
    envelope = AgentEnvelope.model_validate(raw)
    if envelope.contract_version != contract_version:
        raise ValueError("agent_contract_version_mismatch")
    if envelope.agent_name != agent_name:
        raise ValueError("agent_identity_mismatch")
    if envelope.status == "refused" and envelope.result:
        raise ValueError("refusal_must_not_include_result")
    return envelope


def validate_application_resolution_proposal(
    raw: Any,
    *,
    candidate_ids: set[str],
) -> ApplicationResolutionProposal:
    proposal = ApplicationResolutionProposal.model_validate(raw)
    if proposal.selected_candidate_id is not None and proposal.selected_candidate_id not in candidate_ids:
        raise ValueError("agent_selected_unknown_application_candidate")
    for rationale in proposal.candidate_rationales:
        if set(rationale) != {"candidate_id", "reason"}:
            raise ValueError("application_candidate_rationale_invalid")
        if rationale["candidate_id"] not in candidate_ids:
            raise ValueError("agent_referenced_unknown_application_candidate")
    return proposal


def validate_documentation_assessment(
    raw: Any,
    *,
    source_ids: set[str],
    allowed_gaps: set[str],
) -> DocumentationResearchAssessment:
    assessment = DocumentationResearchAssessment.model_validate(raw)
    for item in assessment.source_assessments:
        if set(item) != {"source_id", "relevance", "reason"}:
            raise ValueError("documentation_source_assessment_invalid")
        if item["source_id"] not in source_ids:
            raise ValueError("agent_referenced_unknown_documentation_source")
        if item["relevance"] not in {"high", "medium", "low", "not_relevant"}:
            raise ValueError("documentation_relevance_invalid")
    if not set(assessment.coverage_gaps).issubset(allowed_gaps):
        raise ValueError("agent_proposed_unknown_documentation_gap")
    return assessment


def validate_test_planning_proposal(
    raw: Any,
    *,
    claim_ids: set[str],
    max_proposals: int = 40,
    claim_key_to_id: dict[str, str] | None = None,
) -> TestPlanningProposal:
    """Keep every well-formed proposal; drop only the ones that cannot be trusted.

    One proposal citing a claim key instead of its ID, or running a little
    long, used to invalidate the whole planner response. Claim keys are now
    mapped to IDs, over-long text is trimmed, and proposals that still cite
    unknown claims are dropped individually.
    """
    if not isinstance(raw, dict):
        raise ValueError("agent_test_proposal_invalid")
    key_map = claim_key_to_id or {}
    limits = {"objective": 500, "rationale": 1000, "expected_observation": 1000}
    cleaned: list[dict[str, Any]] = []
    for item in raw.get("proposals", []) if isinstance(raw.get("proposals"), list) else []:
        if not isinstance(item, dict):
            continue
        candidate = dict(item)
        for field, limit in limits.items():
            value = candidate.get(field)
            if isinstance(value, str) and len(value) > limit:
                candidate[field] = value[: limit - 3].rstrip() + "..."
        refs = candidate.get("source_claim_ids")
        if isinstance(refs, list):
            mapped = [key_map.get(ref, ref) if isinstance(ref, str) else ref for ref in refs]
            candidate["source_claim_ids"] = list(dict.fromkeys(mapped))
            if not set(candidate["source_claim_ids"]).issubset(claim_ids):
                continue
        try:
            cleaned.append(TestProposal.model_validate(candidate).model_dump())
        except ValidationError:
            continue
    omitted = raw.get("omitted_checks", [])
    proposal = TestPlanningProposal.model_validate({
        "proposals": cleaned[:max_proposals],
        "omitted_checks": [item for item in omitted if isinstance(item, str)] if isinstance(omitted, list) else [],
    })
    return proposal


def build_agent_failure_assessment(agent_name: str, error: Exception) -> dict[str, Any]:
    """Preserve a safe, stable classification when an advisory agent fails."""
    raw_code = getattr(error, "code", None)
    code = raw_code if isinstance(raw_code, str) and raw_code else "agent_proposal_invalid"
    lowered = code.casefold()
    if "rate_limited" in lowered:
        status = "rate_limited"
    elif "transport" in lowered or "unavailable" in lowered or "request_rejected" in lowered:
        status = "unavailable"
    elif "incomplete" in lowered:
        status = "incomplete"
    else:
        status = "invalid"
    return {
        "status": status,
        "failure_code": code,
        "limitations": [f"{agent_name}_agent_{status}"],
    }
