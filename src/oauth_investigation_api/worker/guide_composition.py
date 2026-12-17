"""Stage 7 guide composition orchestration and lease-fenced draft persistence.

This module composes from a reconciled Stage 1–6 snapshot. Model generation is
injected so this boundary can be tested without network calls or credentials.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from .application_resolution import _append_event, _timestamp
from .guide_composition_contract import (
    GuideCompositionInput,
    UpstreamStage,
    map_managed_oauth,
)
from .guide_composition_models import (
    BACKEND_OWNED_FIELDS,
    assemble_guide_document,
    guide_composer_json_schema,
    validate_guide_document,
)
from .lease import WorkerLease, WorkerLeaseRepository
from .official_identity import strip_domain_suffix

STAGE_NAME = "guide_composition"
INPUT_CONTRACT = "guide_composition.input.v1"
OUTPUT_CONTRACT = "guide_composition.output.v1"
MAX_COMPOSER_CONTEXT_BYTES = 480 * 1024
MAX_COMPOSER_EXCERPT_CHARS = 4000
_COMPOSER_STAGE_OUTPUT_OMITTED_KEYS = frozenset({
    "sources", "claims", "tests", "identity_diagnostics", "identity_evidence",
    "fetch_observation", "rejected_claims", "claim_diagnostics",
})
MAX_COMPOSER_OUTPUT_BYTES = 160 * 1024
MAX_GUIDE_DOCUMENT_BYTES = 256 * 1024

Composer = Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]


class GuideCompositionError(RuntimeError):
    """Stable, non-sensitive Stage 7 composition failure."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return slug or "unknown-application"


def _domain(value: str) -> str:
    parsed = urlsplit(value)
    return (parsed.hostname or "").lower()


DEFAULT_SCENARIO_KEY = "default_third_party_web_app"


def _scenario_fields(snapshot: GuideCompositionInput) -> dict[str, Any]:
    raw = snapshot.scenario_input
    environment = raw.get("environment", "unknown")
    if environment not in {"development", "testing", "production", "unknown"}:
        environment = "unknown"
    scopes = raw.get("requested_scopes", [])
    if not isinstance(scopes, list) or any(not isinstance(item, str) for item in scopes):
        scopes = []
    description = raw.get("description") if isinstance(raw.get("description"), str) else None
    use_case = raw.get("use_case") if isinstance(raw.get("use_case"), str) else None
    if not (description or "").strip() and not (use_case or "").strip():
        # The description is optional at submission. Rather than treating a
        # missing scenario as a blocker, assume the most common integration:
        # a multi-tenant web app acting on behalf of its users. The guide says
        # so once, and a submitted description always takes precedence.
        name = snapshot.application.canonical_name
        assumed_use_case = (
            f"A SaaS web application lets its own users connect their {name} account "
            f"and authorises it to call the {name} API on their behalf, using the "
            "OAuth 2.0 authorization code flow from a server-side backend."
        )
        return {
            "id": raw.get("id"),
            "scenario_key": DEFAULT_SCENARIO_KEY,
            "title": f"Let users connect their {name} account to your web app",
            "oauth_app_type": "third_party_web_application",
            "distribution_model": "public_multi_tenant",
            "environment": "production",
            "use_case": assumed_use_case,
            "description": assumed_use_case,
            "requested_scopes": scopes,
            "assumed": True,
        }
    return {
        "id": raw.get("id"),
        "scenario_key": str(raw.get("scenario_key") or "user_described"),
        "title": str(raw.get("title") or use_case or _first_sentence(description) or "OAuth integration scenario"),
        "oauth_app_type": str(raw.get("oauth_app_type") or "unknown"),
        "distribution_model": str(raw.get("distribution_model") or "unknown"),
        "environment": environment,
        "use_case": use_case,
        "description": description,
        "requested_scopes": scopes,
        "assumed": False,
    }


def _first_sentence(value: str | None, limit: int = 120) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = " ".join(value.split())
    match = re.match(r"(.+?[.!?])(\s|$)", text)
    sentence = match.group(1) if match else text
    return sentence if len(sentence) <= limit else sentence[: limit - 3].rstrip() + "..."


def _source_type(source: Any) -> str:
    category = source.metadata.get("document_category")
    mapping = {
        "developer_overview": "developer_portal",
        "oauth_setup": "oauth_documentation",
        "provider_configuration": "oauth_documentation",
        "application_registration": "developer_portal",
        "approval_and_verification": "approval_documentation",
        "security_policy": "security_policy",
        "pricing_documentation": "pricing_documentation",
        "api_reference": "api_reference",
    }
    return mapping.get(category, "other")


def _evidence_coverage(snapshot: GuideCompositionInput) -> str:
    """Derive coverage from Stage 4's persisted per-category coverage map."""
    stage = next(item for item in snapshot.stages if item.stage_name == "evidence_extraction")
    coverage = stage.output_json.get("coverage")
    if not isinstance(coverage, dict) or not coverage:
        return "unknown"
    statuses = [
        item.get("status") for item in coverage.values()
        if isinstance(item, dict) and isinstance(item.get("status"), str)
    ]
    if len(statuses) != len(coverage):
        return "unknown"
    if all(status == "found" for status in statuses):
        return "complete"
    if any(status in {"found", "inferred", "unverified", "conflicting"} for status in statuses):
        return "partial"
    if all(status == "missing" for status in statuses):
        return "limited"
    return "unknown"


_INTERNAL_NOTE_MARKERS = (
    "specialist", "advisory", "model-proposed", "deterministic", "storage limit",
    "supplied source records", "supplied records", "no external sources",
    "bounded attempt", "per-attempt", "execution cap", "could not be fully retrieved",
    "retrievable, usable excerpt", "persisted claim", "contract validation",
    "agent-executable", "_agent_", "not_configured",
)
# Stages whose limitations describe how the pipeline ran rather than what a
# developer needs to know. The testing section already reports test coverage.
_PIPELINE_NOTE_STAGES = frozenset({"application_resolution", "test_planning", "browser_execution"})


def _is_internal_note(stage_name: str, description: str) -> bool:
    lowered = description.casefold()
    if stage_name in _PIPELINE_NOTE_STAGES:
        return True
    if " " not in description.strip():
        return True  # bare diagnostic codes such as test_planner_agent_invalid
    return any(marker in lowered for marker in _INTERNAL_NOTE_MARKERS)


def _upstream_limitation_texts(snapshot: GuideCompositionInput) -> list[tuple[str, str]]:
    collected: list[tuple[str, str]] = []
    for stage in snapshot.stages:
        raw = stage.output_json.get("limitations", [])
        raw = list(raw) if isinstance(raw, list) else []
        assessment = stage.output_json.get("agent_assessment")
        if isinstance(assessment, dict):
            agent_status = assessment.get("status")
            if agent_status in {
                "refused", "not_configured", "unavailable", "rate_limited",
                "incomplete", "invalid",
            }:
                failure_code = assessment.get("failure_code")
                detail = f" ({failure_code})" if isinstance(failure_code, str) and failure_code else ""
                raw.append(f"{stage.stage_name} specialist agent {agent_status}{detail}.")
            agent_limitations = assessment.get("limitations", [])
            if isinstance(agent_limitations, list):
                raw.extend(agent_limitations)
        if stage.stage_name == "managed_oauth_lookup":
            raw = [*raw, *map_managed_oauth(stage).get("limitations", [])]
        for item in raw:
            if isinstance(item, str) and item.strip():
                collected.append((stage.stage_name, " ".join(item.split())))
    return collected


def _pipeline_notes(snapshot: GuideCompositionInput) -> list[str]:
    """Internal diagnostics kept for transparency in metadata, not shown as limitations."""
    notes: list[str] = []
    seen: set[str] = set()
    for stage_name, description in _upstream_limitation_texts(snapshot):
        if not _is_internal_note(stage_name, description):
            continue
        note = f"{stage_name}: {description}"
        if note.casefold() not in seen:
            seen.add(note.casefold())
            notes.append(note)
    return notes


def _mandatory_limitations(snapshot: GuideCompositionInput) -> list[dict[str, Any]]:
    """Carry forward developer-relevant upstream limitations even if the model omits them."""
    result: list[dict[str, Any]] = []
    counters: Counter[str] = Counter()
    for stage_name, description in _upstream_limitation_texts(snapshot):
        if _is_internal_note(stage_name, description):
            continue
        counters[stage_name] += 1
        index = counters[stage_name]
        lowered = description.casefold()
        if "conflict" in lowered or "contradict" in lowered:
            category = "source_conflict"
        elif "approval" in lowered or "review" in lowered:
            category = "approval_uncertainty"
        elif stage_name == "managed_oauth_lookup":
            category = "provider_policy_uncertainty"
        elif stage_name in {"documentation_discovery", "evidence_extraction"}:
            category = "documentation_gap"
        else:
            category = "other"
        severity = "high" if any(word in lowered for word in ("failed", "blocked", "conflict", "unavailable")) else (
            "medium" if any(word in lowered for word in (
                "partial", "missing", "truncated", "unknown", "refused",
            )) else "low"
        )
        next_action = (
            "Resolve the conflicting official statements before relying on this requirement."
            if category == "source_conflict" else
            "Confirm the current approval requirements with the provider."
            if category == "approval_uncertainty" else
            "Confirm managed OAuth availability and provider-side setup requirements."
            if category == "provider_policy_uncertainty" else
            "Check the provider's current documentation for this requirement."
            if category == "documentation_gap" else
            "Review this limitation before proceeding."
        )
        result.append({
            "limitation_key": f"{stage_name}-{index}",
            "category": category,
            "description": description,
            "severity": severity,
            "related_claim_keys": [],
            "recommended_next_action": next_action,
        })
    return result


MAX_GUIDE_LIMITATIONS = 6
_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}
_NOT_A_CONFLICT = re.compile(r"not (?:treated as |considered )?(?:a )?conflict|no conflict|do(?:es)? not conflict")
_WORD = re.compile(r"[a-z0-9]+")
# Agent notes that state an absence and tell the developer nothing
# ("No outside sources or information were used.").
_EMPTY_NOTE = re.compile(
    r"^\W*(?:no|none of the) (?:outside|external|additional|other|third[- ]party) "
    r"(?:sources?|information|data)(?: or (?:sources?|information|data))? (?:were|was) used\W*$"
    r"|^\W*(?:none|n/?a|no limitations?(?: found| identified)?)\W*$",
    re.IGNORECASE,
)
_STOPWORDS = frozenset(
    "a an and are as be by for from in is it its of on or that the this to was were with not "
    "do does any some supplied excerpt excerpts provider".split()
)


def _limitation_words(text: str) -> set[str]:
    return {word for word in _WORD.findall(text.casefold()) if word not in _STOPWORDS and len(word) > 2}


def _covered_by(words: set[str], existing: list[set[str]]) -> bool:
    """True when an existing limitation already says most of the same thing."""
    if not words:
        return True
    for other in existing:
        if not other:
            continue
        overlap = len(words & other)
        if overlap / len(words) >= 0.5 or overlap / len(words | other) >= 0.35:
            return True
    return False


def _merge_mandatory_limitations(
    draft: dict[str, Any], snapshot: GuideCompositionInput
) -> dict[str, Any]:
    """Add upstream limitations the composer missed, without duplicates or noise.

    The composer already sees every upstream limitation in its context and is
    asked for the few that matter. Backend items are added only when no
    composer limitation covers them, statements that explicitly say there is
    no conflict are dropped, and the list is capped so the guide stays readable.
    """
    merged = dict(draft)
    current = [
        item for item in merged.get("limitations", [])
        if isinstance(item, dict) and not _EMPTY_NOTE.search(str(item.get("description", "")).strip())
    ]
    covered = [
        _limitation_words(f"{item.get('description', '')} {item.get('recommended_next_action', '')}")
        for item in current
    ]
    categories = {item.get("category") for item in current}
    exact = {
        " ".join(str(item.get("description", "")).split()).casefold(): index
        for index, item in enumerate(current)
    }
    additions: list[dict[str, Any]] = []
    for item in _mandatory_limitations(snapshot):
        description = item["description"]
        key = " ".join(description.split()).casefold()
        if key in exact:
            # Same statement: the backend's category and severity win.
            existing = current[exact[key]]
            related = set(existing.get("related_claim_keys", [])) | set(item.get("related_claim_keys", []))
            current[exact[key]] = {**existing, **item, "related_claim_keys": sorted(related)}
            continue
        if _NOT_A_CONFLICT.search(description.casefold()) or _EMPTY_NOTE.search(description.strip()):
            continue
        if item["category"] == "approval_uncertainty" and (
            categories & {"approval_uncertainty", "provider_policy_uncertainty"}
        ):
            continue
        words = _limitation_words(description)
        if _covered_by(words, covered):
            continue
        covered.append(words)
        additions.append(item)
    room = max(0, MAX_GUIDE_LIMITATIONS - len(current))
    additions.sort(key=lambda item: _SEVERITY_RANK.get(item.get("severity"), 3))
    merged["limitations"] = [*current, *additions[:room]]
    return merged


EVIDENCE_POINTS = 40
COVERAGE_POINTS = 20
VERIFICATION_POINTS = 20
ROUTE_POINTS = 20
_EVIDENCE_TARGET_CLAIMS = 15


def _readiness(
    snapshot: GuideCompositionInput,
    coverage: str,
    managed_auth: dict[str, Any],
    status_counts: Counter[str],
    total_tests: int,
) -> dict[str, Any]:
    """Deterministic 0-100 score: how far a developer can rely on this guide.

    Computed only from the trusted snapshot so Stage 8 can rebuild it exactly.
    """
    verified = [
        claim for claim in snapshot.claims
        if claim.verification == "verified"
        and claim.evidence_level in {"official_documentation", "confirmed_through_testing"}
    ]
    if not snapshot.claims and not snapshot.sources:
        return {
            "score": None,
            "score_explanation": [],
            "evidence_coverage": coverage,
            "assessment_status": "not_assessed",
        }
    evidence_points = round(EVIDENCE_POINTS * min(len(verified), _EVIDENCE_TARGET_CLAIMS) / _EVIDENCE_TARGET_CLAIMS)
    coverage_points = {"complete": COVERAGE_POINTS, "partial": COVERAGE_POINTS // 2}.get(coverage, 0)
    passed = status_counts.get("passed", 0)
    failed = status_counts.get("failed", 0)
    executed = passed + failed + status_counts.get("inconclusive", 0)
    verification_points = (
        round(VERIFICATION_POINTS * passed / executed) if executed else 0
    )
    managed_ready = (
        managed_auth.get("availability") == "available"
        and managed_auth.get("custom_oauth_app_required") == "not_required"
    )
    official_sources = sum(
        1 for source in snapshot.sources
        if source.source_authority == "official" and source.retrieval_status == "retrieved"
        and source.stage_name == "documentation_discovery"
    )
    route_points = ROUTE_POINTS if managed_ready else (ROUTE_POINTS // 2 if official_sources >= 3 else 0)
    explanation = [
        {
            "factor": "Official evidence",
            "impact": "high" if evidence_points >= 30 else "medium" if evidence_points >= 15 else "low",
            "points": evidence_points,
            "explanation": (
                f"{len(verified)} requirement(s) are quoted verbatim from official documentation "
                f"({EVIDENCE_POINTS} points at {_EVIDENCE_TARGET_CLAIMS} or more)."
            ),
            "evidence_claim_keys": [claim.claim_key or str(claim.id) for claim in verified][:20],
        },
        {
            "factor": "Topic coverage",
            "impact": "high" if coverage_points == COVERAGE_POINTS else "medium" if coverage_points else "low",
            "points": coverage_points,
            "explanation": {
                "complete": "Every OAuth topic the agent looks for was found in official documentation.",
                "partial": "Some OAuth topics were found in official documentation; others remain open.",
            }.get(coverage, "Official documentation coverage of the OAuth topics is limited or unknown."),
            "evidence_claim_keys": [],
        },
        {
            "factor": "Automated verification",
            "impact": "high" if verification_points >= 15 else "medium" if verification_points else "low",
            "points": verification_points,
            "explanation": (
                f"{passed} of {executed} executed check(s) passed ({total_tests} planned)."
                if executed else "No automated checks were executed."
            ),
            "evidence_claim_keys": [],
        },
        {
            "factor": "Ready-made route",
            "impact": "high" if route_points == ROUTE_POINTS else "medium" if route_points else "low",
            "points": route_points,
            "explanation": (
                "Composio managed OAuth is available, so no custom OAuth app or provider review is needed for that route."
                if managed_ready else
                f"No managed route; {official_sources} official documentation page(s) describe the self-built route."
            ),
            "evidence_claim_keys": [],
        },
    ]
    return {
        "score": max(0, min(100, evidence_points + coverage_points + verification_points + route_points)),
        "score_explanation": explanation,
        "evidence_coverage": coverage,
        "assessment_status": "assessed" if verified else "provisional",
    }


def _backend_fields(snapshot: GuideCompositionInput, generated_at: datetime) -> dict[str, Any]:
    app = snapshot.application
    latest_stages = {stage.stage_name: stage for stage in snapshot.stages}
    managed_auth = map_managed_oauth(latest_stages["managed_oauth_lookup"])

    source_keys = {str(source.id): str(source.id) for source in snapshot.sources}
    claims = []
    for claim in snapshot.claims:
        refs = [ref for ref in claim.source_refs if str(ref.source_id) in source_keys]
        conflicts = [
            (other.claim_key or str(other.id)) for other in snapshot.claims
            if claim.contradiction_group and other.id != claim.id
            and other.contradiction_group == claim.contradiction_group
        ]
        related_test_ids = sorted(
            str(test.id) for test in snapshot.tests
            if str(claim.id) in test.test_plan.get("source_claim_ids", [])
        )
        claims.append({
            "claim_key": claim.claim_key or str(claim.id),
            "claim_text": claim.claim_text,
            "plain_summary": (
                claim.metadata.get("summary")
                if isinstance(claim.metadata.get("summary"), str) else None
            ),
            "claim_value": claim.metadata.get("claim_value"),
            "claim_category": claim.metadata.get("claim_type") or "unknown",
            "evidence_level": claim.evidence_level,
            "confidence_level": claim.confidence,
            "verification_status": claim.verification,
            "source_keys": [str(ref.source_id) for ref in refs],
            "test_run_ids": related_test_ids,
            "applicability": (
                claim.metadata.get("applicability")
                if isinstance(claim.metadata.get("applicability"), dict) else {}
            ),
            "limitations": list(claim.metadata.get("limitations", []))
            if isinstance(claim.metadata.get("limitations", []), list) else [],
            "conflicts_with_claim_keys": conflicts,
        })

    sources = []
    for source in snapshot.sources:
        sources.append({
            "source_key": str(source.id),
            "title": source.title or source.source_url,
            "url": source.canonical_url or source.source_url,
            "domain": _domain(source.canonical_url or source.source_url),
            "source_type": _source_type(source),
            "authority_level": source.source_authority,
            "relevance": (
                "high" if source.source_authority == "official" and source.retrieval_status == "retrieved"
                else "medium" if source.source_authority in {"official", "third_party"}
                else "low"
            ),
            "retrieved_at": source.retrieved_at.isoformat() if source.retrieved_at else None,
            "last_updated_at": None,
            "supporting_claim_keys": [
                claim.claim_key or str(claim.id)
                for claim in snapshot.claims
                if any(ref.source_id == source.id for ref in claim.source_refs)
            ],
        })

    checks_performed: list[dict[str, Any]] = []
    checks_not_performed: list[dict[str, Any]] = []
    status_counts: Counter[str] = Counter()
    for test in snapshot.tests:
        result = test.execution_result if isinstance(test.execution_result, dict) else {}
        assertions = test.assertions if isinstance(test.assertions, list) else []
        passed = bool(assertions) and all(
            isinstance(item, dict) and item.get("status") == "passed"
            for item in assertions
        )
        failed = any(
            isinstance(item, dict) and item.get("status") == "failed"
            for item in assertions
        )
        executed = test.status in {"completed", "failed"}
        if executed:
            result_status = "passed" if test.status == "completed" and passed else (
                "failed" if failed or test.status == "failed" else "inconclusive"
            )
            status_counts[result_status] += 1
            checks_performed.append({
                "test_key": str(test.id),
                "title": test.test_name,
                "description": str(test.test_plan.get("description") or test.test_name),
                "test_type": test.test_type,
                "status": result_status,
                "executed_at": test.completed_at.isoformat() if test.completed_at else None,
                "observed_result": str(result.get("summary") or result.get("reason") or result_status),
                "test_run_id": str(test.id),
                "evidence_claim_keys": [
                    claim.claim_key or str(claim.id)
                    for claim in snapshot.claims
                    if str(claim.id) in test.test_plan.get("source_claim_ids", [])
                ],
                "limitations": list(result.get("limitations", []))
                if isinstance(result.get("limitations", []), list) else [],
            })
        else:
            status_counts["skipped"] += 1
            checks_not_performed.append({
                "test_key": str(test.id),
                "title": test.test_name,
                "reason": str(test.test_plan.get("reason") or "This test was planned but not executed."),
                "execution_blocker": result.get("reason") if isinstance(result.get("reason"), str) else None,
                "related_claim_keys": [
                    claim.claim_key or str(claim.id)
                    for claim in snapshot.claims
                    if str(claim.id) in test.test_plan.get("source_claim_ids", [])
                ],
            })

    total = len(snapshot.tests)
    if not total:
        overall = "not_started"
    elif status_counts["failed"]:
        overall = "failed"
    elif status_counts["passed"] == total:
        overall = "passed"
    elif status_counts["passed"]:
        overall = "partially_passed"
    elif checks_performed:
        overall = "blocked" if all(item["status"] == "inconclusive" for item in checks_performed) else "partially_passed"
    else:
        overall = "not_started"

    coverage = _evidence_coverage(snapshot)
    backend_fields = {
        "schema_version": "1.0",
        "application": {
            "id": str(app.application_id),
            "slug": _slug(app.canonical_name),
            "name": _display_name(app.canonical_name),
            "provider_name": _display_name(app.canonical_name),
            "canonical_domain": app.canonical_domain,
            "website_url": app.website_url,
            "developer_portal_url": app.developer_url,
            "logo_url": None,
        },
        "scenario": _scenario_fields(snapshot),
        "managed_auth": managed_auth,
        "readiness": _readiness(snapshot, coverage, managed_auth, status_counts, total),
        "testing": {
            "overall_status": overall,
            "checks_performed": checks_performed,
            "checks_not_performed": checks_not_performed,
            "summary": {
                "total": total,
                "passed": status_counts["passed"],
                "failed": status_counts["failed"],
                "blocked": status_counts["blocked"],
                "skipped": status_counts["skipped"],
                "inconclusive": status_counts["inconclusive"],
            },
        },
        "sources": sources,
        "evidence_summary": claims,
        "metadata": {
            "guide_version": 1,
            "generated_at": generated_at.isoformat(),
            "last_verified_at": max(
                (
                    test.completed_at for test in snapshot.tests
                    if test.completed_at
                    and test.status == "completed"
                    and bool(test.assertions)
                    and all(
                        isinstance(assertion, dict) and assertion.get("status") == "passed"
                        for assertion in test.assertions
                    )
                ),
                default=None,
            ).isoformat() if any(
                test.completed_at
                and test.status == "completed"
                and bool(test.assertions)
                and all(
                    isinstance(assertion, dict) and assertion.get("status") == "passed"
                    for assertion in test.assertions
                )
                for test in snapshot.tests
            ) else None,
            "generation_method": "live_agent",
            "investigation_run_id": str(snapshot.run_id),
            "source_count": len(sources),
            "claim_count": len(claims),
            "pipeline_notes": _pipeline_notes(snapshot),
        },
    }
    if set(backend_fields) != set(BACKEND_OWNED_FIELDS):
        raise GuideCompositionError("backend_field_assembly_invalid")
    return backend_fields


COMPOSER_INSTRUCTIONS = [
    # Audience and goal
    "Write for a developer who must decide today whether and how to integrate this provider. Be concrete, specific and brief; no filler, no generic OAuth tutorials, no restating the obvious.",
    "Write the guide for the supplied scenario. If scenario.assumed is true, the user gave no description: write for that assumed scenario and mention the assumption once in overview.tldr. Never create a setup step, blocker or prerequisite that only asks someone to clarify the scenario.",
    # Evidence discipline
    "Facts about the provider (endpoints, scopes, redirect URI rules, credentials, approval requirements, token behaviour, policies) must come from the supplied claims or source excerpts. Cite claim keys in evidence_claim_keys wherever a claim supports a statement. If only a source excerpt states it, leave evidence_claim_keys empty. Never invent claim keys, URLs or scope names.",
    "Use claim applicability and the source page context: when the provider has several app types (for example GitHub Apps versus OAuth apps, internal versus public apps), say which type each fact applies to and do not mix them.",
    "Prefer evidence_summary entries with claim_value for exact values such as endpoint URLs, scope names, limits and lifetimes.",
    # Estimates (approved: labelled estimates are allowed)
    "Always give an estimate for overview.difficulty, estimates.setup_effort and estimates.approval_wait. Use basis official_documentation when the documentation states it, inferred when you derive it from the evidence (for example the number and kind of setup steps, whether review or verification is mentioned, plan requirements), and set the matching confidence (high, medium, low). Use unknown or null only when there is truly no basis at all.",
    "Difficulty rubric: easy = self-serve registration, standard authorization code flow, no review, under 1 hour. moderate = several configuration choices or app types, sensitive scopes, or a paid plan, 1 to 4 hours. difficult = mandatory app review, security assessment, domain or business verification, or partner approval. very_difficult = restricted partner programmes or multi-week audits. Give two to five difficulty_reasons tied to evidence.",
    "Setup effort: give minimum_hours and maximum_hours for a competent developer following this guide, and make it consistent with the sum of setup_steps estimated_minutes. List the assumptions.",
    "Approval wait: if the evidence does not mention any review, verification or approval for the scenario, use status not_required with basis inferred and confidence medium or low, minimum_days 0 and maximum_days 0, and say in notes that no review step is documented for this scenario. If review is documented, give a day range and status known or variable.",
    "If managed_auth.availability is available and custom_oauth_app_required is not_required, the Composio managed route needs no provider app and no provider review for the developer. Explain that in overview.recommended_path, and still document the self-built route in setup_steps.",
    # Structure
    "overview.tldr: two to four sentences: the recommended route, difficulty, effort range and approval wait, and the single most important gotcha.",
    "overview.recommended_path: managed_auth, custom_oauth_app or either, with a one or two sentence rationale.",
    "setup_steps: the end-to-end path to a working self-built OAuth integration for the scenario: register the app, configure redirect URIs, choose scopes or permissions, obtain credentials, implement the authorization and token exchange, handle refresh, and request review if required. Usually four to eight steps. Each step needs concrete instructions, form_fields when the provider shows a registration form, a portal_url (the exact console or settings page where the developer performs the step, for example the provider's developer settings or app dashboard URL, when it appears in any source excerpt or claim; otherwise the most specific official documentation URL for that step), estimated_minutes, and warnings for gotchas.",
    "oauth_configuration: fill app_types, endpoints, pkce, token_behavior, supported_flows, redirect_uri_requirements, scopes and credentials_required from the evidence. An authorization code flow always needs a client identifier; list the client ID and, for confidential clients, the client secret, marked sensitive.",
    "overview.common_pitfalls: three to six provider-specific mistakes that cost developers time, each with prevention, cited where possible.",
    "approval: describe review stages, requirements and possible_rejection_reasons only when evidence supports them; otherwise keep them empty and explain the status.",
    "agent_vs_human: be specific about which steps an agent can do (reading docs, generating config, writing the code) and which need a human (signing in, accepting terms, creating secrets, submitting for review).",
    "blockers: only real risks that can stop or delay the integration (review, verification, plan requirements, restrictions). Do not list missing documentation as a blocker; put documentation gaps in limitations.",
    "limitations: at most five, each a developer-relevant uncertainty with a recommended next action. Do not mention the agent, pipeline, stages, specialists, excerpts or validation.",
    "Voice: write for the developer, about the provider. Never say 'supplied', 'the supplied evidence', 'excerpts', 'sources provided' or 'the stated scenario'; say what the provider's documentation does or does not state (for example 'LinkedIn's docs don't state token lifetimes') and refer to the scenario as 'this guide assumes ...'.",
    # Safety
    "Do not claim a planned test was executed. Do not include secrets or credential values.",
    "Return only the composer-owned Guide JSON sections.",
]


def build_composer_context(snapshot: GuideCompositionInput) -> dict[str, Any]:
    """Build bounded, JSON-safe model context from the reconciled snapshot."""
    # Stage outputs repeat the sources, claims and tests that are supplied
    # below, and carry large diagnostics. Drop those copies so real
    # investigations fit the composer context; the snapshot itself (used for
    # provenance and Stage 8 validation) is unchanged.
    stages = {
        stage.stage_name: {
            "status": stage.status,
            "output": {
                key: value
                for key, value in (stage.output_json or {}).items()
                if key not in _COMPOSER_STAGE_OUTPUT_OMITTED_KEYS
            } if isinstance(stage.output_json, dict) else stage.output_json,
        }
        for stage in snapshot.stages
    }
    context = {
        "application": snapshot.application.model_dump(mode="json"),
        "scenario": _scenario_fields(snapshot),
        "managed_auth": map_managed_oauth(
            next(stage for stage in snapshot.stages if stage.stage_name == "managed_oauth_lookup")
        ),
        "stages": stages,
        "sources": [
            {
                "source_id": str(source.id),
                "url": source.canonical_url or source.source_url,
                "title": source.title,
                "authority": source.source_authority,
                "retrieval_status": source.retrieval_status,
                # Claims carry the verbatim evidence; excerpts give context.
                "excerpt": (source.content_excerpt or "")[:MAX_COMPOSER_EXCERPT_CHARS] or None,
            }
            for source in snapshot.sources
        ],
        "claims": [claim.model_dump(mode="json") for claim in snapshot.claims],
        "tests": [test.model_dump(mode="json") for test in snapshot.tests],
        "instructions": COMPOSER_INSTRUCTIONS,
    }
    encoded = json.dumps(context, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_COMPOSER_CONTEXT_BYTES:
        raise GuideCompositionError("composer_context_too_large")
    return context




def _unknown_claim_keys(value: Any, valid: set[str]) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "evidence_claim_keys" and isinstance(item, list):
                found.update(k for k in item if isinstance(k, str) and k not in valid)
            else:
                found |= _unknown_claim_keys(item, valid)
    elif isinstance(value, list):
        for item in value:
            found |= _unknown_claim_keys(item, valid)
    return found


def _strip_unknown_claim_keys(value: Any, valid: set[str]) -> Any:
    """Remove citations to claims that do not exist; the item stays, unverified."""
    if isinstance(value, dict):
        return {
            key: (
                [k for k in item if isinstance(k, str) and k in valid]
                if key == "evidence_claim_keys" and isinstance(item, list)
                else _strip_unknown_claim_keys(item, valid)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_strip_unknown_claim_keys(item, valid) for item in value]
    return value


def _validate_composer_material_support(
    draft: dict[str, Any], snapshot: GuideCompositionInput
) -> None:
    """Fail closed when generated material OAuth instructions lack claim support."""
    valid_claim_keys = {
        claim.claim_key or str(claim.id) for claim in snapshot.claims
    }

    def require(entries: Any, *, predicate=lambda _item: True) -> None:
        if not isinstance(entries, list):
            return
        for item in entries:
            if not isinstance(item, dict) or not predicate(item):
                continue
            keys = item.get("evidence_claim_keys")
            # Prototype policy (12 Dec 2026): an instruction without claim keys
            # is allowed and is reported by Stage 8 as an unverified evidence
            # gap. A key that does not resolve to a supplied claim is still a
            # fabricated reference and fails closed.
            if (
                not isinstance(keys, list)
                or any(not isinstance(key, str) or key not in valid_claim_keys for key in keys)
            ):
                raise GuideCompositionError("composer_material_support_missing")

    oauth = draft.get("oauth_configuration")
    if isinstance(oauth, dict):
        require(oauth.get("supported_flows"), predicate=lambda item: item.get("supported") is True)
        require(oauth.get("redirect_uri_requirements"))
        require(oauth.get("required_scopes"))
        require(oauth.get("optional_scopes"))
        require(oauth.get("credentials_required"), predicate=lambda item: item.get("required") is True)

    approval = draft.get("approval")
    if isinstance(approval, dict):
        require(approval.get("requirements"))

    require(draft.get("blockers"))
    sensitive_actions = {
        "oauth_configuration",
        "redirect_uri_configuration",
        "scope_configuration",
        "credential_generation",
        "approval_submission",
    }
    require(
        draft.get("setup_steps"),
        predicate=lambda item: item.get("action_type") in sensitive_actions,
    )


def _fill_effort_from_steps(draft: dict[str, Any]) -> dict[str, Any]:
    """Derive an effort range from step minutes when the model left it empty."""
    estimates = draft.get("estimates")
    steps = draft.get("setup_steps")
    if not isinstance(estimates, dict) or not isinstance(steps, list):
        return draft
    effort = estimates.get("setup_effort")
    if not isinstance(effort, dict) or effort.get("minimum_hours") is not None or effort.get("maximum_hours") is not None:
        return draft
    minutes = [
        step.get("estimated_minutes") for step in steps
        if isinstance(step, dict) and isinstance(step.get("estimated_minutes"), int)
        and step.get("required", True)
    ]
    if not minutes:
        return draft
    total_hours = sum(minutes) / 60
    filled = {
        **effort,
        "minimum_hours": round(total_hours, 1),
        "maximum_hours": round(max(total_hours * 2, total_hours + 0.5), 1),
        "basis": "inferred",
        "assumptions": [
            *[item for item in effort.get("assumptions", []) if isinstance(item, str)],
            "Derived from the estimated minutes of the required setup steps; the upper bound allows for debugging and review.",
        ],
    }
    filled["confidence"] = "low"
    return {**draft, "estimates": {**estimates, "setup_effort": filled}}


_SUPPLIED_PHRASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bassuming the (?:supplied|stated) ", re.I), "For the "),
    (re.compile(r"\bno supplied (?:official )?(?:evidence|excerpts?|sources?|material|documentation|records?|data)\b", re.I), "no official documentation"),
    (re.compile(r"\b(?:the )?(?:supplied|stated) ((?:[\w,-]+ ){0,6}?)scenario\b", re.I), r"the assumed \1scenario"),
    # "One supplied source", "two supplied excerpts": keep the count, drop the pipeline word.
    (re.compile(r"\b(one|a|an|each|every|any|this|that|these|those|some|several|two|three|four|five|\d+) supplied (?:official )?(sources?|excerpts?|pages?|records?|documents?)\b", re.I), r"\1 official \2"),
    (re.compile(r"\b(?:the )?supplied (?:official )?(?:evidence|excerpts?|sources?|material|documentation|records?|data)\b", re.I), "the available official documentation"),
    (re.compile(r"\bsupplied\b ", re.I), ""),
)
_SENTENCE_START = re.compile(r"(^|[.!?:]\s+)(the available official documentation|the assumed|no official documentation)\b")


def _developer_voice(value: Any) -> Any:
    """Remove pipeline wording ('the supplied evidence') from guide text."""
    if isinstance(value, str):
        text = value
        for pattern, replacement in _SUPPLIED_PHRASES:
            text = pattern.sub(replacement, text)
        if text != value:
            # A rewritten phrase that now opens a sentence gets a capital letter.
            text = _SENTENCE_START.sub(lambda m: m.group(1) + m.group(2)[:1].upper() + m.group(2)[1:], text)
            if text[:1].islower() and value[:1].isupper():
                text = text[:1].upper() + text[1:]
        return text
    if isinstance(value, list):
        return [_developer_voice(item) for item in value]
    if isinstance(value, dict):
        return {key: _developer_voice(item) for key, item in value.items()}
    return value


def _fill_portal_urls(draft: dict[str, Any], snapshot: GuideCompositionInput) -> dict[str, Any]:
    """Link each step without a portal_url to the official page its evidence came from."""
    steps = draft.get("setup_steps")
    if not isinstance(steps, list):
        return draft
    official_ids = {source.id for source in snapshot.sources if source.source_authority == "official"}
    claim_urls: dict[str, str] = {}
    for claim in snapshot.claims:
        if not claim.claim_key:
            continue
        for ref in claim.source_refs:
            if (
                ref.source_id in official_ids
                and ref.source_url.startswith("https://")
                and "/.well-known/" not in ref.source_url
            ):
                claim_urls.setdefault(claim.claim_key, ref.source_url)
                break
    fallback_url = next(
        (
            url
            for url in [snapshot.application.developer_url]
            + [
                source.canonical_url or source.source_url
                for source in snapshot.sources
                if source.source_authority == "official" and source.retrieval_status == "retrieved"
            ]
            if isinstance(url, str) and url.startswith("https://") and "/.well-known/" not in url
        ),
        None,
    )
    filled = []
    for step in steps:
        if isinstance(step, dict) and "/.well-known/" in str(step.get("portal_url") or ""):
            step = {**step, "portal_url": None}
        if isinstance(step, dict) and not step.get("portal_url"):
            url = next(
                (claim_urls[key] for key in step.get("evidence_claim_keys", []) if key in claim_urls),
                None,
            )
            if not url:
                url = fallback_url
            if url:
                step = {**step, "portal_url": url}
        filled.append(step)
    return {**draft, "setup_steps": filled}


def _display_name(name: str) -> str:
    """Older app rows kept the name as typed ("netflix"); show it title-cased."""
    if not isinstance(name, str):
        return name
    name = strip_domain_suffix(name)
    return name.title() if name == name.lower() else name


def _sanitize_step_dependencies(draft: dict[str, Any]) -> dict[str, Any]:
    """Keep only dependencies on earlier, existing steps (no self, duplicates or cycles).

    The composer sometimes invents a prerequisite key (Salesforce: "callback_ready")
    that is not a step. Dropping it keeps the order intact; a dependency can only
    point backwards, so the graph is always acyclic.
    """
    steps = draft.get("setup_steps")
    if not isinstance(steps, list):
        return draft
    order: dict[str, int] = {}
    for index, step in enumerate(steps):
        if isinstance(step, dict) and isinstance(step.get("step_key"), str):
            order.setdefault(step["step_key"], index)
    cleaned = []
    for index, step in enumerate(steps):
        if isinstance(step, dict) and isinstance(step.get("depends_on"), list):
            kept: list[str] = []
            for dependency in step["depends_on"]:
                if (
                    isinstance(dependency, str)
                    and dependency in order
                    and order[dependency] < index
                    and dependency not in kept
                ):
                    kept.append(dependency)
            step = {**step, "depends_on": kept}
        cleaned.append(step)
    return {**draft, "setup_steps": cleaned}


_SCOPE_TOKEN = re.compile(r"^[A-Za-z][A-Za-z0-9_.:/\-]{1,99}$")
MAX_EXAMPLE_SCOPES = 8


def _scope_tokens(value: str) -> list[str]:
    """Scope strings in a claim value: comma/semicolon lists, or a space-separated
    list whose every word looks like a scope ("chat:write channels:read"), never
    the words of a sentence or a duration ("30 days")."""
    tokens: list[str] = []
    for piece in re.split(r"[,;\n]+", value):
        words = [word.strip("`'\"()[]") for word in piece.split()]
        if len(words) > 1 and not all(re.search(r"[:./_]", word) for word in words):
            continue
        tokens.extend(
            word for word in words
            if _SCOPE_TOKEN.match(word) and not word.endswith((":", ".", "/"))
        )
    return tokens


def _fill_example_scopes(draft: dict[str, Any], snapshot: GuideCompositionInput) -> dict[str, Any]:
    """List documented scopes as examples when the composer left both scope lists empty.

    Without a use-case description the composer cannot say which scopes are
    required, so it often returns none (Slack, Zoom) although the evidence names
    real scope values. Showing them as optional examples, each linked to its
    claim, tells the developer what the scope strings look like without claiming
    they are needed.
    """
    oauth = draft.get("oauth_configuration")
    if not isinstance(oauth, dict) or oauth.get("required_scopes") or oauth.get("optional_scopes"):
        return draft
    examples: list[dict[str, Any]] = []
    seen: set[str] = set()
    for claim in snapshot.claims:
        if claim.metadata.get("claim_type") != "scope_permission":
            continue
        value = claim.metadata.get("claim_value")
        if not isinstance(value, str):
            continue
        summary = claim.metadata.get("summary")
        description = summary if isinstance(summary, str) and summary.strip() else claim.claim_text
        for token in _scope_tokens(value):
            if token in seen:
                continue
            seen.add(token)
            examples.append({
                "scope": token,
                "display_name": token,
                "description": str(description)[:500],
                "purpose": "Example scope named in the provider's documentation; request only the scopes your use case needs.",
                "approval_sensitive": None,
                "user_consent_required": None,
                "evidence_claim_keys": [claim.claim_key or str(claim.id)],
            })
            if len(examples) >= MAX_EXAMPLE_SCOPES:
                break
        if len(examples) >= MAX_EXAMPLE_SCOPES:
            break
    if not examples:
        return draft
    return {**draft, "oauth_configuration": {**oauth, "optional_scopes": examples}}


_CLARIFY_SCENARIO = re.compile(r"clarif|unspecified scenario|scenario (?:is )?(?:unspecified|unknown|undefined)", re.IGNORECASE)
MIN_CLAIMS_FOR_ESTIMATES = 5
MAX_COMPOSER_LIMITATIONS = 5


def guide_usefulness_issues(draft: dict[str, Any], claim_count: int) -> list[str]:
    """Developer-usefulness gate for a composer draft (separate from safety checks)."""
    issues: list[str] = []
    overview = draft.get("overview") if isinstance(draft.get("overview"), dict) else {}
    estimates = draft.get("estimates") if isinstance(draft.get("estimates"), dict) else {}
    effort = estimates.get("setup_effort") if isinstance(estimates.get("setup_effort"), dict) else {}
    wait = estimates.get("approval_wait") if isinstance(estimates.get("approval_wait"), dict) else {}
    steps = [item for item in draft.get("setup_steps", []) if isinstance(item, dict)]
    oauth = draft.get("oauth_configuration") if isinstance(draft.get("oauth_configuration"), dict) else {}
    if not str(overview.get("tldr") or "").strip():
        issues.append("overview.tldr is empty: give the route, difficulty, effort, approval wait and top gotcha.")
    if claim_count >= MIN_CLAIMS_FOR_ESTIMATES:
        if overview.get("difficulty") == "unknown":
            issues.append("overview.difficulty is unknown: apply the difficulty rubric and give a labelled estimate.")
        if effort.get("minimum_hours") is None or effort.get("maximum_hours") is None:
            issues.append("estimates.setup_effort has no hour range: estimate it from the setup steps.")
        if wait.get("status") == "unknown":
            issues.append("estimates.approval_wait is unknown: follow the approval-wait instruction and label the basis and confidence.")
        if len(steps) < 3:
            issues.append("setup_steps has fewer than three steps: describe the full self-built path from registration to a working token exchange.")
    for collection, label in (
        (steps, "setup_steps"),
        (draft.get("blockers", []), "blockers"),
        (draft.get("prerequisites", []), "prerequisites"),
    ):
        for item in collection if isinstance(collection, list) else []:
            if isinstance(item, dict) and _CLARIFY_SCENARIO.search(
                f"{item.get('title', '')} {item.get('description', '')}"
            ):
                issues.append(f"{label} contains a 'clarify the scenario' item: write for the supplied scenario instead.")
                break
    flows_text = " ".join(
        f"{item.get('flow', '')} {item.get('description', '')}"
        for item in oauth.get("supported_flows", []) if isinstance(item, dict)
    ).casefold()
    if "authorization code" in flows_text and not oauth.get("credentials_required"):
        issues.append("oauth_configuration.credentials_required is empty although an authorization code flow is described.")
    limitations = draft.get("limitations")
    if isinstance(limitations, list) and len(limitations) > MAX_COMPOSER_LIMITATIONS:
        issues.append(f"limitations has {len(limitations)} items: keep the five most important for a developer.")
    return issues


async def _repair_draft(
    composer: Composer,
    context: dict[str, Any],
    schema: dict[str, Any],
    draft: dict[str, Any],
    issues: list[str],
) -> dict[str, Any] | None:
    repair_context = {
        **context,
        "previous_draft": draft,
        "repair_feedback": issues,
        "instructions": [
            *context["instructions"],
            "A previous draft is supplied with repair_feedback. Return a complete improved draft that fixes every feedback item while keeping all evidence rules.",
        ],
    }
    try:
        repaired = await composer(repair_context, schema)
    except Exception:
        return None
    return repaired if isinstance(repaired, dict) else None


async def compose_guide(
    snapshot: GuideCompositionInput,
    composer: Composer,
    *,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    """Run injected structured generation, then deterministically assemble the guide."""
    if not isinstance(snapshot, GuideCompositionInput):
        raise TypeError("A validated GuideCompositionInput is required.")
    # Revalidate even an existing Pydantic instance: model_copy(update=...) can
    # bypass validators, and Stage 7 must not trust a stale or mutated snapshot.
    try:
        snapshot = GuideCompositionInput.model_validate(snapshot.model_dump(mode="python"))
    except Exception:
        raise GuideCompositionError("composition_input_invalid") from None
    if not callable(composer):
        raise TypeError("A composer callable is required.")
    context = build_composer_context(snapshot)
    managed_auth = context["managed_auth"]
    schema = guide_composer_json_schema()
    draft = await composer(context, schema)
    if not isinstance(draft, dict):
        raise GuideCompositionError("composer_output_invalid")
    if "limitations" not in draft:
        raise GuideCompositionError("composer_output_invalid")
    try:
        draft_bytes = json.dumps(
            draft, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise GuideCompositionError("composer_output_invalid") from None
    if len(draft_bytes) > MAX_COMPOSER_OUTPUT_BYTES:
        raise GuideCompositionError("composer_output_too_large")
    valid_claim_keys = {claim.claim_key or str(claim.id) for claim in snapshot.claims}
    unknown_keys = _unknown_claim_keys(draft, valid_claim_keys)
    unknown_keys_removed = 0
    if unknown_keys:
        # A citation to a claim that does not exist must never reach the
        # guide. Ask once for a corrected draft; if it still cites unknown
        # claims, drop those citations so the items show as unverified
        # instead of failing the whole investigation.
        repaired = await _repair_draft(composer, context, schema, draft, [
            "evidence_claim_keys must only contain claim_key values from the supplied claims; "
            "these keys do not exist: " + ", ".join(sorted(unknown_keys)[:20]),
        ])
        if (
            isinstance(repaired, dict) and "limitations" in repaired
            and not _unknown_claim_keys(repaired, valid_claim_keys)
            and len(json.dumps(repaired, ensure_ascii=False, default=str).encode("utf-8")) <= MAX_COMPOSER_OUTPUT_BYTES
        ):
            draft = repaired
        else:
            unknown_keys_removed = len(unknown_keys)
            draft = _strip_unknown_claim_keys(draft, valid_claim_keys)
    _validate_composer_material_support(draft, snapshot)
    issues_before = guide_usefulness_issues(draft, len(snapshot.claims))
    issues_after = issues_before
    repaired_used = False
    if issues_before:
        repaired = await _repair_draft(composer, context, schema, draft, issues_before)
        if repaired is not None and "limitations" in repaired:
            try:
                repaired_bytes = json.dumps(
                    repaired, ensure_ascii=False, separators=(",", ":"), allow_nan=False
                ).encode("utf-8")
                if len(repaired_bytes) <= MAX_COMPOSER_OUTPUT_BYTES:
                    repaired = _strip_unknown_claim_keys(repaired, valid_claim_keys)
                    _validate_composer_material_support(repaired, snapshot)
                    candidate_issues = guide_usefulness_issues(repaired, len(snapshot.claims))
                    if len(candidate_issues) < len(issues_before):
                        draft, issues_after, repaired_used = repaired, candidate_issues, True
            except (TypeError, ValueError, GuideCompositionError):
                pass
    backend_fields = _backend_fields(snapshot, generated_at or _utc_now())
    try:
        draft = _fill_effort_from_steps(draft)
        draft = _sanitize_step_dependencies(draft)
        draft = _fill_portal_urls(draft, snapshot)
        draft = _fill_example_scopes(draft, snapshot)
        draft = _merge_mandatory_limitations(draft, snapshot)
        draft = _developer_voice(draft)
        guide = assemble_guide_document(draft, backend_fields)
    except Exception:
        raise GuideCompositionError("guide_validation_failed") from None
    return {
        "contract_version": OUTPUT_CONTRACT,
        "composition_status": "completed",
        "guide_json": guide,
        "generation": {
            "provider": getattr(composer, "provider_name", None) or "injected_composer",
            "model": getattr(composer, "model", None) or "unknown",
            "structured_output": "composer_only_schema",
            "schema_version": "oauth-guide-1.0",
            "quality_gate": {
                "issues_before_repair": issues_before,
                "repair_applied": repaired_used,
                "remaining_issues": issues_after,
                "unknown_claim_keys_removed": unknown_keys_removed,
            },
        },
    }


def persist_stage7_draft(
    repository: WorkerLeaseRepository,
    lease: WorkerLease,
    *,
    stage_run_id: UUID,
    trace_id: UUID,
    started_event_id: UUID,
    attempt_number: int,
    started_at: datetime,
    output: dict[str, Any],
) -> None:
    """Persist the Stage 7 draft in output_json under the current lease.

    The caller creates the stage row and stage.started event before invoking this
    helper. No guide-version insert or publication function is called here.
    """
    if not isinstance(repository, WorkerLeaseRepository) or not isinstance(lease, WorkerLease):
        raise TypeError("A worker repository and current lease are required.")
    if not isinstance(output, dict):
        raise GuideCompositionError("stage_output_invalid")
    if output.get("contract_version") != OUTPUT_CONTRACT or not isinstance(output.get("guide_json"), dict):
        raise GuideCompositionError("stage_output_invalid")
    stage_status = output.get("composition_status")
    if stage_status != "completed":
        raise GuideCompositionError("stage_output_not_completed")
    generation = output.get("generation")
    if (
        not isinstance(generation, dict)
        or not all(
            isinstance(generation.get(key), str) and generation.get(key).strip()
            for key in ("provider", "model", "structured_output", "schema_version")
        )
        or generation.get("structured_output") != "composer_only_schema"
        or generation.get("schema_version") != "oauth-guide-1.0"
    ):
        raise GuideCompositionError("stage_output_invalid")
    try:
        guide = validate_guide_document(output["guide_json"])
    except Exception:
        raise GuideCompositionError("guide_validation_failed") from None
    metadata = guide.get("metadata")
    if (
        not isinstance(metadata, dict)
        or metadata.get("investigation_run_id") != str(lease.run_id)
        or not isinstance(metadata.get("generated_at"), str)
    ):
        raise GuideCompositionError("guide_run_identity_mismatch")
    try:
        guide_bytes = json.dumps(
            guide, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise GuideCompositionError("guide_serialization_failed") from None
    if len(guide_bytes) > MAX_GUIDE_DOCUMENT_BYTES:
        raise GuideCompositionError("guide_document_too_large")
    persisted_output = {**output, "guide_json": guide}
    event_type = "stage.completed"
    completed_at = _utc_now()
    with repository.fenced_transaction(lease) as connection:
        row = connection.execute(
            """
            SELECT id,status FROM private.oauth_investigation_stage_runs
            WHERE id=%s AND run_id=%s AND stage_name=%s FOR UPDATE
            """,
            (stage_run_id, lease.run_id, STAGE_NAME),
        ).fetchone()
        if row is None or row[1] is not None:
            raise GuideCompositionError("stage_row_not_writable")
        duration_ms = max(0, int((completed_at - started_at).total_seconds() * 1000))
        event = {
            "event_id": str(uuid4()),
            "event_version": "1.0",
            "event_type": event_type,
            "event_timestamp": _timestamp(completed_at),
            "run_id": str(lease.run_id),
            "trace_id": str(trace_id),
            "stage_run_id": str(stage_run_id),
            "parent_event_id": str(started_event_id),
            "sequence_number": 1,
            "producer": {
                "producer_type": "deterministic_service",
                "producer_name": STAGE_NAME,
                "producer_version": "1.0",
            },
            "payload": {
                "stage_name": STAGE_NAME,
                "attempt_number": attempt_number,
                "stage_status": stage_status,
                "started_at": _timestamp(started_at),
                "completed_at": _timestamp(completed_at),
                "duration_ms": duration_ms,
            },
            "artifact_refs": [],
            "error": None,
            "metadata": {"idempotency_key": f"stage-{stage_status}:{stage_run_id}"},
        }
        _append_event(connection, lease, event)
        updated = connection.execute(
            """
            UPDATE private.oauth_investigation_stage_runs
            SET output_json=%s::jsonb,updated_at=clock_timestamp()
            WHERE id=%s AND run_id=%s AND stage_name=%s
            """,
            (
                json.dumps(persisted_output, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                stage_run_id, lease.run_id, STAGE_NAME,
            ),
        )
        if getattr(updated, "rowcount", 1) != 1:
            raise GuideCompositionError("stage_row_not_writable")
