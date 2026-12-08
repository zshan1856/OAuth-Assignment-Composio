"""Evidence-aware, policy-bounded OAuth test planning.

This stage converts persisted Stage 4 claims into planned verification tasks.
Safety classifications are deterministic: model output cannot authorize account
changes, credential creation, application submission, or OAuth consent actions.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from typing import Any
from uuid import UUID, uuid4

from .application_resolution import _append_event, _timestamp
from .lease import WorkerLease, WorkerLeaseRepository
from .specialized_agent_contracts import (
    validate_agent_envelope,
    validate_test_planning_proposal,
)

STAGE_NAME = "test_planning"
INPUT_CONTRACT = "test_planning.input.v1"
OUTPUT_CONTRACT = "test_planning.output.v1"
MAX_PLANNED_TESTS = 160

PRODUCER = {
    "producer_type": "deterministic_service",
    "producer_name": STAGE_NAME,
    "producer_version": "1.0",
}

COVERAGE_CATEGORIES = (
    "oauth_flow",
    "scopes_permissions",
    "redirect_uri",
    "client_credentials",
    "application_registration",
    "approval",
    "restrictions",
    "prerequisites",
)
CLAIM_TYPE_TO_COVERAGE = {
    "oauth_flow": "oauth_flow",
    "scope_permission": "scopes_permissions",
    "redirect_uri": "redirect_uri",
    "client_credentials": "client_credentials",
    "application_registration": "application_registration",
    "provider_approval": "approval",
    "restriction": "restrictions",
    "prerequisite": "prerequisites",
}
CONFIGURATION_CLAIM_TYPES = {
    "scope_permission",
    "redirect_uri",
    "client_credentials",
    "application_registration",
    "provider_approval",
}
EVIDENCE_STATUSES = {"verified", "inferred", "unverified", "conflicting"}


class TestPlanningError(RuntimeError):
    """Stable, non-sensitive Stage 5 failure."""


@dataclass(frozen=True)
class TestPlanningExecution:
    status: str
    planned_test_count: int
    reason: str


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            raise TestPlanningError("persisted_json_invalid") from None
    if not isinstance(value, dict):
        raise TestPlanningError("persisted_json_object_invalid")
    return value


def _json_array(value: Any) -> list[Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            raise TestPlanningError("persisted_json_invalid") from None
    if not isinstance(value, list):
        raise TestPlanningError("persisted_json_array_invalid")
    return value


def _stage_event(
    *,
    lease: WorkerLease,
    trace_id: UUID,
    event_type: str,
    payload: dict[str, Any],
    idempotency_key: str,
    stage_run_id: UUID | None = None,
    parent_event_id: UUID | None = None,
    timestamp: datetime | None = None,
) -> dict[str, Any]:
    occurred_at = timestamp or _utc_now()
    return {
        "event_id": str(uuid4()),
        "event_version": "1.0",
        "event_type": event_type,
        "event_timestamp": _timestamp(occurred_at),
        "run_id": str(lease.run_id),
        "trace_id": str(trace_id),
        "stage_run_id": str(stage_run_id) if stage_run_id else None,
        "parent_event_id": str(parent_event_id) if parent_event_id else None,
        "sequence_number": 1,
        "producer": dict(PRODUCER),
        "payload": payload,
        "artifact_refs": [],
        "error": None,
        "metadata": {"idempotency_key": idempotency_key},
    }


def _safety_boundaries() -> list[dict[str, Any]]:
    return [
        {
            "action": "Create or rotate provider OAuth client credentials",
            "disposition": "prohibited",
            "reason": "The prototype must not create, retrieve, expose or rotate real provider secrets.",
        },
        {
            "action": "Submit or modify an external OAuth application registration",
            "disposition": "prohibited",
            "reason": "External provider-account changes are outside the approved browser execution scope.",
        },
        {
            "action": "Grant scopes, change permissions or modify provider account settings",
            "disposition": "prohibited",
            "reason": "Only read-only public-page inspection is agent-executable in this prototype.",
        },
        {
            "action": "View, copy or record a provider client-secret value",
            "disposition": "prohibited",
            "reason": "The prototype may verify that credentials are configured, but must never reveal, copy or persist secret values.",
        },
        {
            "action": "Complete real OAuth consent or authorize a real user connection",
            "disposition": "prohibited",
            "reason": "The prototype does not perform real OAuth authorization or use real user tokens.",
        },
        {
            "action": "Read a private provider dashboard or account-specific approval state",
            "disposition": "human_only",
            "reason": "A human must access their own provider account and perform any private inspection.",
        },
    ]


def _claim_coverage_status(claims: list[dict[str, Any]], category: str) -> str:
    statuses = {
        claim["evidence_status"]
        for claim in claims
        if CLAIM_TYPE_TO_COVERAGE[claim["claim_type"]] == category
    }
    if "conflicting" in statuses:
        return "conflicting"
    if "verified" in statuses:
        return "found"
    if "inferred" in statuses:
        return "inferred"
    if "unverified" in statuses:
        return "unverified"
    return "missing"


def _make_plan_item(
    *,
    test_type: str,
    test_name: str,
    objective: str,
    action: str,
    execution_owner: str,
    execution_mode: str,
    safety_classification: str,
    requires_credentials: bool,
    requires_user_approval: bool,
    requires_provider_approval: bool,
    expected_result: str,
    source_claim_ids: list[str],
    source_refs: list[dict[str, Any]],
    limitations: list[str],
) -> dict[str, Any]:
    return {
        "test_run_id": str(uuid4()),
        "test_type": test_type,
        "test_name": test_name[:200],
        "plan": {
            "contract_version": "oauth_test_plan_item.v1",
            "objective": objective,
            "action": action,
            "execution_owner": execution_owner,
            "execution_mode": execution_mode,
            "safety_classification": safety_classification,
            "requires_credentials": requires_credentials,
            "requires_user_approval": requires_user_approval,
            "requires_provider_approval": requires_provider_approval,
            "expected_result": expected_result,
            "source_claim_ids": source_claim_ids,
            "source_refs": source_refs,
            "limitations": limitations,
        },
    }


def build_test_plan(
    claims: list[dict[str, Any]],
    *,
    application_name: str,
    coverage_categories: tuple[str, ...] = COVERAGE_CATEGORIES,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[str]]:
    """Create a bounded set of test plans from validated Stage 4 claims."""
    plans: list[dict[str, Any]] = []
    limitations: list[str] = []

    for claim in claims:
        claim_id = claim["claim_id"]
        claim_type = claim["claim_type"]
        category = CLAIM_TYPE_TO_COVERAGE[claim_type]
        claim_text = claim["claim_text"]
        status = claim["evidence_status"]
        refs = claim["source_refs"]
        urls = sorted({ref["source_url"] for ref in refs})
        source_ids = sorted({ref["source_id"] for ref in refs})
        base_limitation = (
            ["The Stage 2 source excerpt may be truncated; the browser check must inspect the live official page."]
            if any(ref.get("excerpt_truncated") for ref in refs)
            else []
        )

        if status == "verified":
            plans.append(_make_plan_item(
                test_type="documentation_verification",
                test_name=f"Verify documented requirement: {claim['claim_key']}",
                objective=f"Confirm the documented {category.replace('_', ' ')} requirement for {application_name}.",
                action="Open the cited official public documentation in a controlled browser and verify that the quoted requirement is still visible and consistent.",
                execution_owner="agent",
                execution_mode="read_only_browser",
                safety_classification="read_only",
                requires_credentials=False,
                requires_user_approval=False,
                requires_provider_approval=False,
                expected_result="The cited requirement is visible on the official page and matches the persisted claim without changing provider state.",
                source_claim_ids=[claim_id],
                source_refs=refs,
                limitations=base_limitation,
            ))
            if claim_type in CONFIGURATION_CLAIM_TYPES:
                plans.append(_make_plan_item(
                    test_type="provider_configuration_review",
                    test_name=f"Human review of provider setting: {claim['claim_key']}",
                    objective=f"Confirm whether the developer's provider-side configuration reflects the documented {category.replace('_', ' ')} requirement.",
                    action=(
                        "A human checks whether client credentials are configured without revealing, copying or recording any client-secret value."
                        if claim_type == "client_credentials"
                        else "A human reviews the relevant provider-console setting without saving or changing anything; the agent must not access private account pages."
                    ),
                    execution_owner="human",
                    execution_mode="human_read_only_review",
                    safety_classification="human_only",
                    requires_credentials=True,
                    requires_user_approval=True,
                    requires_provider_approval=(claim_type == "provider_approval"),
                    expected_result="The human records whether the current setting matches the documented requirement; no setting is modified.",
                    source_claim_ids=[claim_id],
                    source_refs=refs,
                    limitations=["The agent cannot inspect private provider-account state.", *base_limitation],
                ))
        else:
            reason = (
                "Conflicting official statements require comparison before a definitive setup instruction is given."
                if status == "conflicting"
                else "The available evidence is inferred or unverified and must not be treated as a confirmed provider requirement."
            )
            plans.append(_make_plan_item(
                test_type="evidence_reconciliation",
                test_name=f"Reconcile evidence: {claim['claim_key']}",
                objective=f"Resolve the {status} evidence for {category.replace('_', ' ')}.",
                action="A controlled browser inspection compares the cited official pages and captures the exact relevant text; it does not submit forms or change settings.",
                execution_owner="agent",
                execution_mode="read_only_browser",
                safety_classification="read_only",
                requires_credentials=False,
                requires_user_approval=False,
                requires_provider_approval=False,
                expected_result="The evidence can be confirmed, remains explicitly uncertain, or is escalated for human review.",
                source_claim_ids=[claim_id],
                source_refs=refs,
                limitations=[reason, *base_limitation],
            ))
            plans.append(_make_plan_item(
                test_type="human_evidence_review",
                test_name=f"Human review of uncertain evidence: {claim['claim_key']}",
                objective=f"Review the unresolved {category.replace('_', ' ')} finding.",
                action="A human reviews the cited source excerpts and decides whether the finding is sufficient for the integration guide.",
                execution_owner="human",
                execution_mode="human_review",
                safety_classification="human_only",
                requires_credentials=False,
                requires_user_approval=True,
                requires_provider_approval=False,
                expected_result="The finding is accepted with evidence, kept uncertain, or marked as unresolved; no external account is changed.",
                source_claim_ids=[claim_id],
                source_refs=refs,
                limitations=[reason],
            ))

    for category in coverage_categories:
        category_claims = [
            claim for claim in claims
            if CLAIM_TYPE_TO_COVERAGE[claim["claim_type"]] == category
        ]
        if not category_claims:
            plans.append(_make_plan_item(
                test_type="coverage_gap_followup",
                test_name=f"Follow up missing requirement: {category}",
                objective=f"Determine whether official information is available for {category.replace('_', ' ')}.",
                action="Record the requirement as unknown until an official source or a human-confirmed provider instruction is available; do not infer that no requirement exists.",
                execution_owner="human",
                execution_mode="human_research_followup",
                safety_classification="not_verifiable",
                requires_credentials=False,
                requires_user_approval=True,
                requires_provider_approval=False,
                expected_result="An authoritative source is identified, or the requirement remains explicitly unverified.",
                source_claim_ids=[],
                source_refs=[],
                limitations=["Stage 4 did not establish this requirement in the available official documentation excerpts."],
            ))

    if len(plans) > MAX_PLANNED_TESTS:
        plans = plans[:MAX_PLANNED_TESTS]
        limitations.append(
            f"The plan was capped at {MAX_PLANNED_TESTS} items; remaining candidate actions were not scheduled."
        )

    coverage: dict[str, dict[str, Any]] = {}
    for category in coverage_categories:
        category_claims = [
            claim for claim in claims
            if CLAIM_TYPE_TO_COVERAGE[claim["claim_type"]] == category
        ]
        coverage[category] = {
            "evidence_status": _claim_coverage_status(claims, category),
            "claim_ids": [claim["claim_id"] for claim in category_claims],
            "planned_test_ids": [
                item["test_run_id"] for item in plans
                if any(
                    claim_id in item["plan"]["source_claim_ids"]
                    for claim_id in [claim["claim_id"] for claim in category_claims]
                ) or (not category_claims and item["test_type"] == "coverage_gap_followup"
                      and item["test_name"].endswith(category))
            ],
        }
    return plans, coverage, limitations


class TestPlanningStage:
    """Persist a deterministic, evidence-aware plan for one investigation run."""

    def __init__(self, repository: WorkerLeaseRepository, *, agent_client: Any | None = None) -> None:
        self.repository = repository
        self.agent_client = agent_client

    async def __call__(self, lease: WorkerLease) -> TestPlanningExecution:
        return await self.execute(lease)

    async def execute(self, lease: WorkerLease) -> TestPlanningExecution:
        if not isinstance(lease, WorkerLease):
            raise TypeError("A valid in-memory worker lease is required.")
        snapshot, stage_run_id, attempt_number, started_at, started_event_id, existing, claims = (
            await asyncio.to_thread(self._begin_stage, lease)
        )
        if existing is not None:
            return TestPlanningExecution(
                status=existing.get("planning_status", "blocked"),
                planned_test_count=len(existing.get("tests", [])),
                reason="already_completed",
            )

        if snapshot.get("input_error"):
            output = self._blocked_output(snapshot, snapshot["input_error"])
            await asyncio.to_thread(
                self._persist_result, lease, snapshot, stage_run_id, attempt_number,
                started_at, started_event_id, [], output, "blocked",
            )
            return TestPlanningExecution("blocked", 0, snapshot["input_error"])

        plans, coverage, limitations = build_test_plan(
            claims, application_name=snapshot["canonical_name"]
        )
        agent_assessment: dict[str, Any] = {
            "status": "not_configured",
            "limitations": ["test_planner_agent_not_configured"],
            "proposals": [],
            "omitted_checks": [],
        }
        if self.agent_client is not None:
            try:
                raw_agent = await self.agent_client("test_planner", {
                    "contract_version": "test_planning.agent_input.v1",
                    "application": {
                        "name": snapshot["canonical_name"],
                        "domain": snapshot["canonical_domain"],
                    },
                    "validated_evidence_claims": claims,
                    "permitted_execution_modes": [
                        "read_only_browser", "human_review", "human_research_followup"
                    ],
                    "prohibited_actions": [
                        "credential_creation_or_rotation",
                        "external_application_submission_or_modification",
                        "provider_account_configuration_changes",
                        "real_oauth_consent_or_authorization",
                    ],
                })
                envelope = validate_agent_envelope(
                    raw_agent,
                    contract_version="agent.output.v1",
                    agent_name="test_planner",
                )
                agent_assessment = {
                    "status": envelope.status,
                    "limitations": list(envelope.limitations),
                    "review_questions": list(envelope.review_questions),
                    "proposals": [],
                    "omitted_checks": [],
                }
                if envelope.status in {"completed", "partial", "needs_review"}:
                    proposal = validate_test_planning_proposal(
                        envelope.result,
                        claim_ids={item["claim_id"] for item in claims},
                    )
                    agent_assessment["proposals"] = [
                        item.model_dump(mode="json") for item in proposal.proposals
                    ]
                    agent_assessment["omitted_checks"] = list(proposal.omitted_checks)
                    # Agent suggestions may annotate only deterministic plans
                    # backed by overlapping validated claims. They cannot add
                    # executable tests or alter safety/owner/execution policy.
                    for plan_item in plans:
                        plan_claim_ids = set(plan_item["plan"]["source_claim_ids"])
                        matches = [
                            item for item in proposal.proposals
                            if plan_claim_ids.intersection(item.source_claim_ids)
                        ]
                        if matches:
                            plan_item["plan"]["agent_suggestions"] = [
                                {
                                    "objective": item.objective,
                                    "expected_observation": item.expected_observation,
                                    "rationale": item.rationale,
                                }
                                for item in matches[:3]
                            ]
            except Exception:
                agent_assessment = {
                    "status": "unavailable",
                    "limitations": ["test_planner_agent_output_invalid_or_unavailable"],
                    "proposals": [],
                    "omitted_checks": [],
                }

        if snapshot.get("unvalidated_claim_count", 0):
            limitations.append(
                f"{snapshot['unvalidated_claim_count']} Stage 4 claim(s) were excluded because persisted claim or source references did not reconcile."
            )
        if not claims:
            limitations.append(
                "No validated Stage 4 claims were available; planned items are follow-ups for missing requirements, not evidence that a provider requirement is absent."
            )
        output = {
            "contract_version": OUTPUT_CONTRACT,
            "planning_status": "partial" if limitations else "completed",
            "application": {
                "application_id": str(snapshot["application_id"]),
                "canonical_name": snapshot["canonical_name"],
                "canonical_domain": snapshot["canonical_domain"],
            },
            "evidence_extraction": {
                "stage_run_id": str(snapshot["evidence_stage_run_id"]),
                "contract_version": "evidence_extraction.output.v1",
                "claim_count": len(claims),
            },
            "tests": plans,
            "agent_assessment": agent_assessment,
            "coverage": coverage,
            "safety_boundaries": _safety_boundaries(),
            "limitations": limitations,
            "summary": {
                "planned_test_count": len(plans),
                "agent_executable_count": sum(
                    item["plan"]["execution_owner"] == "agent" for item in plans
                ),
                "human_executable_count": sum(
                    item["plan"]["execution_owner"] == "human" for item in plans
                ),
                "requires_credentials_count": sum(
                    item["plan"]["requires_credentials"] for item in plans
                ),
                "requires_provider_approval_count": sum(
                    item["plan"]["requires_provider_approval"] for item in plans
                ),
                "not_verifiable_count": sum(
                    item["plan"]["safety_classification"] == "not_verifiable" for item in plans
                ),
            },
            "planning_policy": {
                "version": "test_planning_policy.v1",
                "planner": "deterministic",
                "agent_actions": "read_only_public_documentation_only",
                "human_actions": "read_only_review_or_manual_follow_up",
                "prohibited_actions_are_never_scheduled_for_execution": True,
            },
        }
        await asyncio.to_thread(
            self._persist_result, lease, snapshot, stage_run_id, attempt_number,
            started_at, started_event_id, plans, output, "completed",
        )
        return TestPlanningExecution(
            output["planning_status"], len(plans), "test_plan_persisted"
        )

    @staticmethod
    def _blocked_output(snapshot: dict[str, Any], reason: str) -> dict[str, Any]:
        return {
            "contract_version": OUTPUT_CONTRACT,
            "planning_status": "blocked",
            "application": {
                "application_id": str(snapshot["application_id"]),
                "canonical_name": snapshot["canonical_name"],
                "canonical_domain": snapshot["canonical_domain"],
            },
            "evidence_extraction": {
                "stage_run_id": str(snapshot.get("evidence_stage_run_id") or ""),
                "contract_version": "evidence_extraction.output.v1",
                "claim_count": 0,
            },
            "tests": [],
            "coverage": {
                category: {
                    "evidence_status": "missing",
                    "claim_ids": [],
                    "planned_test_ids": [],
                }
                for category in COVERAGE_CATEGORIES
            },
            "safety_boundaries": _safety_boundaries(),
            "limitations": [reason],
            "summary": {
                "planned_test_count": 0,
                "agent_executable_count": 0,
                "human_executable_count": 0,
                "requires_credentials_count": 0,
                "requires_provider_approval_count": 0,
                "not_verifiable_count": 0,
            },
            "planning_policy": {
                "version": "test_planning_policy.v1",
                "planner": "deterministic",
                "agent_actions": "read_only_public_documentation_only",
                "human_actions": "read_only_review_or_manual_follow_up",
                "prohibited_actions_are_never_scheduled_for_execution": True,
            },
        }

    def _begin_stage(
        self, lease: WorkerLease
    ) -> tuple[dict[str, Any], UUID, int, datetime, UUID, dict[str, Any] | None, list[dict[str, Any]]]:
        with self.repository.fenced_transaction(lease) as connection:
            row = connection.execute(
                """
                SELECT r.investigation_id,i.application_id,a.canonical_name,a.canonical_domain
                FROM private.oauth_investigation_runs r
                JOIN private.oauth_investigations i ON i.id=r.investigation_id
                LEFT JOIN private.oauth_applications a ON a.id=i.application_id
                WHERE r.id=%s FOR UPDATE OF r,i
                """,
                (lease.run_id,),
            ).fetchone()
            if row is None:
                raise TestPlanningError("investigation_run_not_found")
            investigation_id, application_id, canonical_name, canonical_domain = row
            if application_id is None or not canonical_name or not canonical_domain:
                raise TestPlanningError("application_resolution_incomplete")

            trace = connection.execute(
                """
                SELECT trace_id FROM private.oauth_investigation_events
                WHERE run_id=%s ORDER BY sequence_number LIMIT 1
                """,
                (lease.run_id,),
            ).fetchone()
            if trace is None:
                raise TestPlanningError("investigation_trace_missing")
            trace_id = UUID(str(trace[0]))

            evidence = connection.execute(
                """
                SELECT id,output_json
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='evidence_extraction'
                  AND output_json IS NOT NULL
                ORDER BY attempt_number DESC LIMIT 1
                """,
                (lease.run_id,),
            ).fetchone()
            evidence_stage_id = UUID(str(evidence[0])) if evidence else None
            input_error = None
            claims: list[dict[str, Any]] = []
            try:
                evidence_output = _json_object(evidence[1]) if evidence else {}
            except TestPlanningError:
                evidence_output = {}
                input_error = "evidence_extraction_output_invalid"
            if not evidence:
                input_error = "evidence_extraction_output_missing"
            elif evidence_output.get("contract_version") != "evidence_extraction.output.v1":
                input_error = "evidence_extraction_contract_invalid"
            elif evidence_output.get("extraction_status") not in {"completed", "partial", "blocked"}:
                input_error = "evidence_extraction_status_invalid"
            else:
                app = evidence_output.get("application")
                if (
                    not isinstance(app, dict)
                    or app.get("application_id") != str(application_id)
                    or app.get("canonical_name") != canonical_name
                    or app.get("canonical_domain") != canonical_domain
                ):
                    input_error = "evidence_extraction_application_mismatch"

            output_claims = evidence_output.get("claims") if isinstance(evidence_output, dict) else None
            if not isinstance(output_claims, list):
                input_error = input_error or "evidence_extraction_claims_invalid"
                output_claims = []
            stage4_sources = evidence_output.get("sources") if isinstance(evidence_output, dict) else None
            if not isinstance(stage4_sources, list):
                input_error = input_error or "evidence_extraction_sources_invalid"
                stage4_sources = []
            stage4_source_ids = {
                item.get("source_id") for item in stage4_sources
                if isinstance(item, dict) and isinstance(item.get("source_id"), str)
            }

            if evidence_stage_id is not None and output_claims and input_error is None:
                db_claims = connection.execute(
                    """
                    SELECT id,claim_key,claim_text,evidence_level,confidence,verification,
                           source_refs,metadata
                    FROM private.oauth_evidence_claims
                    WHERE investigation_id=%s AND run_id=%s AND stage_run_id=%s
                    ORDER BY created_at,id
                    """,
                    (investigation_id, lease.run_id, evidence_stage_id),
                ).fetchall()
                db_by_id = {str(item[0]): item for item in db_claims}
                source_rows = connection.execute(
                    """
                    SELECT gs.id,gs.source_url,gs.content_hash,gs.source_authority,
                           gs.retrieval_status,s.stage_name,gs.content_excerpt
                    FROM private.oauth_guide_sources gs
                    JOIN private.oauth_investigation_stage_runs s
                      ON s.id=gs.stage_run_id AND s.run_id=gs.run_id
                    WHERE gs.investigation_id=%s AND gs.run_id=%s
                    """,
                    (investigation_id, lease.run_id),
                ).fetchall()
                sources_by_id = {str(item[0]): item for item in source_rows}
                seen_claim_ids: set[str] = set()
                for item in output_claims:
                    if not isinstance(item, dict):
                        continue
                    claim_id = item.get("claim_id")
                    if not isinstance(claim_id, str) or claim_id in seen_claim_ids:
                        continue
                    seen_claim_ids.add(claim_id)
                    db_item = db_by_id.get(claim_id)
                    if db_item is None:
                        continue
                    _, claim_key, claim_text, evidence_level, confidence, verification, db_refs, db_meta = db_item
                    try:
                        refs = _json_array(db_refs)
                        metadata = _json_object(db_meta)
                        output_refs = _json_array(item.get("source_refs"))
                    except TestPlanningError:
                        continue
                    if (
                        item.get("claim_key") != claim_key
                        or item.get("claim_text") != claim_text
                        or item.get("evidence_level") != evidence_level
                        or item.get("confidence") != confidence
                        or item.get("verification") != verification
                        or output_refs != refs
                    ):
                        continue
                    claim_type = metadata.get("claim_type")
                    evidence_status = metadata.get("evidence_status")
                    if claim_type not in CLAIM_TYPE_TO_COVERAGE or evidence_status not in EVIDENCE_STATUSES:
                        continue
                    safe_refs: list[dict[str, Any]] = []
                    valid = bool(refs)
                    for ref in refs:
                        if not isinstance(ref, dict) or not isinstance(ref.get("source_id"), str):
                            valid = False
                            break
                        source_row = sources_by_id.get(ref["source_id"])
                        if source_row is None:
                            valid = False
                            break
                        _, source_url, content_hash, authority, retrieval_status, source_stage, excerpt = source_row
                        if (
                            ref["source_id"] not in stage4_source_ids
                            or ref.get("source_url") != source_url
                            or ref.get("content_hash") != content_hash
                            or authority != "official"
                            or retrieval_status != "retrieved"
                            or source_stage != "documentation_discovery"
                        ):
                            valid = False
                            break
                        safe_refs.append({
                            "source_id": ref["source_id"],
                            "source_url": source_url,
                            "source_title": str(ref.get("source_title") or source_url),
                            "content_hash": content_hash,
                            "quote": str(ref.get("quote") or ""),
                            "location": str(ref.get("location") or ""),
                            "support_type": str(ref.get("support_type") or ""),
                            "excerpt_truncated": isinstance(excerpt, str) and len(excerpt) >= 4000,
                        })
                    if valid:
                        claims.append({
                            "claim_id": claim_id,
                            "claim_key": claim_key,
                            "claim_text": claim_text,
                            "claim_type": claim_type,
                            "evidence_status": evidence_status,
                            "evidence_level": evidence_level,
                            "confidence": confidence,
                            "verification": verification,
                            "source_refs": safe_refs,
                        })

            existing = connection.execute(
                """
                SELECT id,attempt_number,started_at,output_json
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name=%s
                ORDER BY attempt_number DESC LIMIT 1 FOR UPDATE
                """,
                (lease.run_id, STAGE_NAME),
            ).fetchone()
            snapshot = {
                "investigation_id": UUID(str(investigation_id)),
                "application_id": UUID(str(application_id)),
                "canonical_name": canonical_name,
                "canonical_domain": canonical_domain,
                "trace_id": trace_id,
                "evidence_stage_run_id": evidence_stage_id,
                "input_error": input_error,
                "unvalidated_claim_count": max(0, len(output_claims) - len(claims)),
            }
            if existing and existing[3] is not None:
                return (
                    snapshot, UUID(str(existing[0])), int(existing[1]), existing[2],
                    UUID(int=0), _json_object(existing[3]), claims,
                )
            if existing and existing[2] is not None:
                stage_run_id = UUID(str(existing[0]))
                attempt_number = int(existing[1])
                started_at = existing[2]
                started_event = connection.execute(
                    """
                    SELECT event_id FROM private.oauth_investigation_events
                    WHERE run_id=%s AND stage_run_id=%s AND event_type='stage.started'
                    ORDER BY sequence_number LIMIT 1
                    """,
                    (lease.run_id, stage_run_id),
                ).fetchone()
                if started_event is None:
                    raise TestPlanningError("active_stage_start_event_missing")
                started_event_id = UUID(str(started_event[0]))
            else:
                attempt_number = 1 if existing is None else int(existing[1]) + 1
                started_at = _utc_now()
                stage_input = {
                    "contract_version": INPUT_CONTRACT,
                    "application_id": str(application_id),
                    "canonical_name": canonical_name,
                    "canonical_domain": canonical_domain,
                    "evidence_extraction_stage_run_id": str(evidence_stage_id) if evidence_stage_id else None,
                    "claim_ids": [claim["claim_id"] for claim in claims],
                    "source_ids": sorted({
                        ref["source_id"] for claim in claims for ref in claim["source_refs"]
                    }),
                    "planning_policy": {
                        "version": "test_planning_policy.v1",
                        "agent_actions": "read_only_public_documentation_only",
                        "human_actions": "read_only_review_or_manual_follow_up",
                        "prohibited_actions": [
                            "credential_creation_or_rotation",
                            "external_application_submission_or_modification",
                            "provider_account_configuration_changes",
                            "real_oauth_consent_or_authorization",
                        ],
                    },
                }
                inserted = connection.execute(
                    """
                    INSERT INTO private.oauth_investigation_stage_runs
                        (run_id,stage_name,attempt_number,input_json,updated_at)
                    VALUES (%s,%s,%s,%s::jsonb,clock_timestamp()) RETURNING id
                    """,
                    (
                        lease.run_id, STAGE_NAME, attempt_number,
                        json.dumps(stage_input, ensure_ascii=False, separators=(",", ":")),
                    ),
                ).fetchone()
                if inserted is None:
                    raise TestPlanningError("stage_row_creation_failed")
                stage_run_id = UUID(str(inserted[0]))
                start_event = _stage_event(
                    lease=lease,
                    trace_id=trace_id,
                    event_type="stage.started",
                    stage_run_id=stage_run_id,
                    payload={
                        "stage_name": STAGE_NAME,
                        "attempt_number": attempt_number,
                        "execution_reason": (
                            "initial" if lease.execution_mode == "initial"
                            else "resume" if lease.execution_mode == "resume" else "retry"
                        ),
                        "started_at": _timestamp(started_at),
                    },
                    idempotency_key=f"stage-started:{stage_run_id}",
                    timestamp=started_at,
                )
                started_event_id, _, replayed = _append_event(connection, lease, start_event)
                if replayed:
                    raise TestPlanningError("new_stage_start_event_replayed")

            return (
                snapshot, stage_run_id, attempt_number, started_at,
                started_event_id, None, claims,
            )

    def _persist_result(
        self,
        lease: WorkerLease,
        snapshot: dict[str, Any],
        stage_run_id: UUID,
        attempt_number: int,
        started_at: datetime,
        started_event_id: UUID,
        plans: list[dict[str, Any]],
        output: dict[str, Any],
        stage_status: str,
    ) -> None:
        if stage_status not in {"completed", "blocked"}:
            raise TestPlanningError("stage_status_invalid")
        completed_at = _utc_now()
        duration_ms = max(0, int((completed_at - started_at).total_seconds() * 1000))
        with self.repository.fenced_transaction(lease) as connection:
            stage = connection.execute(
                """
                SELECT id FROM private.oauth_investigation_stage_runs
                WHERE id=%s AND run_id=%s AND stage_name=%s FOR UPDATE
                """,
                (stage_run_id, lease.run_id, STAGE_NAME),
            ).fetchone()
            if stage is None:
                raise TestPlanningError("stage_row_missing_before_persistence")

            for item in plans:
                plan = item["plan"]
                connection.execute(
                    """
                    INSERT INTO private.oauth_test_runs
                        (id,investigation_id,run_id,stage_run_id,test_name,test_type,status,
                         test_plan,execution_result,assertions,artifacts,browser_metadata)
                    VALUES (%s,%s,%s,%s,%s,%s,'planned',%s::jsonb,'{}'::jsonb,
                            '[]'::jsonb,'[]'::jsonb,'{}'::jsonb)
                    """,
                    (
                        UUID(item["test_run_id"]), snapshot["investigation_id"], lease.run_id,
                        stage_run_id, item["test_name"], item["test_type"],
                        json.dumps(plan, ensure_ascii=False, separators=(",", ":")),
                    ),
                )

            if stage_status == "blocked":
                event_type = "stage.blocked"
                payload = {
                    "stage_name": STAGE_NAME,
                    "attempt_number": attempt_number,
                    "stage_status": "blocked",
                    "blocking_reason": output["limitations"][0],
                    "description": "Test planning could not proceed with the available evidence.",
                }
            else:
                event_type = "stage.completed"
                payload = {
                    "stage_name": STAGE_NAME,
                    "attempt_number": attempt_number,
                    "stage_status": "completed",
                    "started_at": _timestamp(started_at),
                    "completed_at": _timestamp(completed_at),
                    "duration_ms": duration_ms,
                }
            _append_event(
                connection,
                lease,
                _stage_event(
                    lease=lease,
                    trace_id=snapshot["trace_id"],
                    event_type=event_type,
                    stage_run_id=stage_run_id,
                    parent_event_id=started_event_id,
                    payload=payload,
                    idempotency_key=f"stage-{event_type}:{stage_run_id}",
                    timestamp=completed_at,
                ),
            )
            connection.execute(
                """
                UPDATE private.oauth_investigation_stage_runs
                SET output_json=%s::jsonb,updated_at=clock_timestamp()
                WHERE id=%s AND run_id=%s
                """,
                (
                    json.dumps(output, ensure_ascii=False, separators=(",", ":")),
                    stage_run_id,
                    lease.run_id,
                ),
            )
