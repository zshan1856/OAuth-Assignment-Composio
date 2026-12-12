"""Stage 8 deterministic validation of the unpublished Stage 7 OAuth guide draft."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from .application_resolution import _append_event, _timestamp
from .guide_composition import (
    OUTPUT_CONTRACT as STAGE7_OUTPUT_CONTRACT,
    _backend_fields,
)
from .guide_composition_models import BACKEND_OWNED_FIELDS, validate_guide_document
from .guide_composition_repository import load_guide_composition_input
from .guide_composition_stage import GuideCompositionStage
from .lease import WorkerLease, WorkerLeaseRepository

STAGE_NAME = "guide_validation"
INPUT_CONTRACT = "guide_validation.input.v1"
OUTPUT_CONTRACT = "guide_validation.output.v1"
MAX_GUIDE_BYTES = 256 * 1024


class GuideValidationError(RuntimeError):
    """Stable, non-sensitive Stage 8 validation failure."""


@dataclass(frozen=True)
class GuideValidationExecution:
    status: str
    detail: Any = None
    reason: str | None = None


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            raise GuideValidationError("persisted_stage_output_invalid") from None
    if not isinstance(value, dict):
        raise GuideValidationError("persisted_stage_output_invalid")
    return value


NON_BLOCKING_EVIDENCE_GAP_CODES = frozenset({
    "conflicting_evidence_claim",
    "source_without_validated_claim_support",
    "unsupported_oauth_flow",
    "unsupported_redirect_uri_rule",
    "unsupported_required_scope",
    "unsupported_required_credential",
    "unsupported_approval_requirement",
})


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _add_finding(findings: list[dict[str, Any]], code: str, severity: str, path: str, message: str) -> None:
    findings.append({
        "finding_key": code + ":" + path,
        "code": code,
        "severity": severity,
        "path": path,
        "message": message,
    })


def validate_guide_semantics(
    guide_payload: dict[str, Any],
    *,
    expected_run_id: UUID,
    snapshot: Any,
) -> dict[str, Any]:
    """Validate schema, provenance, cross-references, test truth and safety semantics."""
    if not isinstance(guide_payload, dict):
        raise GuideValidationError("guide_document_invalid")
    try:
        raw = json.dumps(
            guide_payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise GuideValidationError("guide_serialization_invalid") from None
    if len(raw) > MAX_GUIDE_BYTES:
        raise GuideValidationError("guide_document_too_large")
    try:
        guide = validate_guide_document(guide_payload)
    except Exception:
        raise GuideValidationError("guide_schema_invalid") from None

    metadata = guide["metadata"]
    if metadata.get("investigation_run_id") != str(expected_run_id):
        raise GuideValidationError("guide_run_identity_mismatch")
    if metadata.get("guide_version") != 1:
        raise GuideValidationError("guide_version_invalid")

    findings: list[dict[str, Any]] = []
    sources = guide["sources"]
    claims = guide["evidence_summary"]
    source_by_key = {item["source_key"]: item for item in sources}
    claim_by_key = {item["claim_key"]: item for item in claims}
    if len(source_by_key) != len(sources):
        raise GuideValidationError("duplicate_source_keys")
    if len(claim_by_key) != len(claims):
        raise GuideValidationError("duplicate_claim_keys")
    if metadata.get("source_count") != len(sources) or metadata.get("claim_count") != len(claims):
        raise GuideValidationError("guide_metadata_counts_mismatch")

    # Every cross-reference must resolve inside this exact guide.
    for index, source in enumerate(sources):
        for key in source["supporting_claim_keys"]:
            if key not in claim_by_key:
                raise GuideValidationError("source_claim_reference_missing")
    for index, claim in enumerate(claims):
        for key in claim["source_keys"]:
            if key not in source_by_key:
                raise GuideValidationError("claim_source_reference_missing")
        for key in claim["conflicts_with_claim_keys"]:
            if key not in claim_by_key or key == claim["claim_key"]:
                raise GuideValidationError("claim_conflict_reference_invalid")
        for test_id in claim["test_run_ids"]:
            if not isinstance(test_id, str):
                raise GuideValidationError("claim_test_reference_invalid")
        if claim["verification_status"] == "conflicting" or claim["conflicts_with_claim_keys"]:
            _add_finding(findings, "conflicting_evidence_claim", "high",
                         "evidence_summary/" + str(index),
                         "This claim conflicts with other evidence and must be resolved before publication.")
        elif claim["verification_status"] in {"unknown", "not_verified", "partially_verified"}:
            _add_finding(findings, "unverified_evidence_claim", "medium",
                         "evidence_summary/" + str(index),
                         "This claim is not fully verified; keep it explicitly qualified.")
        if claim["evidence_level"] == "inferred":
            _add_finding(findings, "inferred_evidence_claim", "medium",
                         "evidence_summary/" + str(index),
                         "This claim is inferred rather than directly confirmed.")
        if claim["evidence_level"] == "unknown":
            _add_finding(findings, "unknown_evidence_claim", "medium",
                         "evidence_summary/" + str(index),
                         "The evidence level for this claim is unknown.")
    # Validate all claim-key references emitted in instructional sections.
    claim_reference_fields = {
        "evidence_claim_keys", "related_claim_keys", "conflicts_with_claim_keys"
    }
    def walk(value: Any, path: str = "") -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                child_path = path + "/" + key
                if key in claim_reference_fields and isinstance(child, list):
                    for item in child:
                        if item not in claim_by_key:
                            raise GuideValidationError("guide_claim_reference_missing")
                walk(child, child_path)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, path + "/" + str(index))
    walk(guide)

    # The source/claim/test arrays must reconcile with the trusted Stage 1–6 snapshot.
    expected_sources = {str(item.id): item for item in snapshot.sources}
    expected_claims = {
        item.claim_key or str(item.id): item for item in snapshot.claims
    }
    expected_tests = {str(item.id): item for item in snapshot.tests}
    if set(source_by_key) != set(expected_sources):
        raise GuideValidationError("guide_source_provenance_mismatch")
    if set(claim_by_key) != set(expected_claims):
        raise GuideValidationError("guide_claim_provenance_mismatch")
    for key, expected in expected_sources.items():
        actual = source_by_key[key]
        expected_url = expected.canonical_url or expected.source_url
        expected_domain = (urlsplit(expected_url).hostname or "").lower()
        expected_claim_keys = sorted(
            claim.claim_key or str(claim.id) for claim in snapshot.claims
            if any(ref.source_id == expected.id for ref in claim.source_refs)
        )
        if (
            actual["url"] != expected_url
            or actual["domain"] != expected_domain
            or actual["authority_level"] != expected.source_authority
            or sorted(actual["supporting_claim_keys"]) != expected_claim_keys
        ):
            raise GuideValidationError("guide_source_record_mismatch")
        # Stage 3 sources document Composio's managed-auth directory response,
        # not the provider's OAuth requirements. They are represented by the
        # managed_auth section and intentionally do not receive Stage 4
        # provider-documentation claims. B5 applies to Stage 2 documentation
        # sources, which may otherwise be presented as support for provider
        # setup instructions.
        if expected.stage_name == "documentation_discovery" and not expected_claim_keys:
            _add_finding(
                findings,
                "source_without_validated_claim_support",
                "high",
                "sources/" + key,
                "This discovered provider-documentation source has no validated evidence claim; it cannot be presented as supporting the OAuth guide.",
            )
    for key, expected in expected_claims.items():
        actual = claim_by_key[key]
        expected_sources_for_claim = sorted(str(ref.source_id) for ref in expected.source_refs)
        if (
            actual["claim_text"] != expected.claim_text
            or actual["evidence_level"] != expected.evidence_level
            or actual["confidence_level"] != expected.confidence
            or actual["verification_status"] != expected.verification
            or sorted(actual["source_keys"]) != expected_sources_for_claim
        ):
            raise GuideValidationError("guide_claim_record_mismatch")
        expected_test_ids = sorted(
            str(test.id) for test in snapshot.tests
            if str(expected.id) in test.test_plan.get("source_claim_ids", [])
        )
        if sorted(actual["test_run_ids"]) != expected_test_ids:
            raise GuideValidationError("guide_claim_test_provenance_mismatch")

    performed = guide["testing"]["checks_performed"]
    not_performed = guide["testing"]["checks_not_performed"]
    test_ids = set(expected_tests)
    seen_test_ids: set[str] = set()
    counts = {"passed": 0, "failed": 0, "blocked": 0, "skipped": 0, "inconclusive": 0}
    for index, item in enumerate(performed):
        test_id = item["test_run_id"]
        if not test_id or test_id not in test_ids or test_id in seen_test_ids:
            raise GuideValidationError("guide_executed_test_reference_invalid")
        seen_test_ids.add(test_id)
        source_test = expected_tests[test_id]
        if source_test.status not in {"completed", "failed"}:
            raise GuideValidationError("planned_test_reported_as_executed")
        if item["status"] == "passed" and (
            source_test.status != "completed"
            or not source_test.assertions
            or any(not isinstance(assertion, dict) or assertion.get("status") != "passed"
                   for assertion in source_test.assertions)
        ):
            raise GuideValidationError("test_reported_passed_without_passing_assertions")
        if item["status"] == "failed" and source_test.status != "failed" and not any(
            isinstance(assertion, dict) and assertion.get("status") == "failed"
            for assertion in source_test.assertions
        ):
            raise GuideValidationError("test_failure_not_supported_by_execution")
        if item["test_key"] != test_id:
            raise GuideValidationError("guide_test_identity_mismatch")
        counts[item["status"]] += 1
    for item in not_performed:
        test_key = item["test_key"]
        if test_key not in test_ids or test_key in seen_test_ids:
            raise GuideValidationError("guide_unexecuted_test_reference_invalid")
        if expected_tests[test_key].status in {"completed", "failed"}:
            raise GuideValidationError("executed_test_reported_as_not_performed")
        seen_test_ids.add(test_key)
        counts["skipped"] += 1
    if seen_test_ids != test_ids:
        raise GuideValidationError("guide_test_coverage_mismatch")
    summary = guide["testing"]["summary"]
    if (
        summary["total"] != len(expected_tests)
        or any(summary[key] != counts[key] for key in counts)
    ):
        raise GuideValidationError("guide_test_summary_mismatch")

    try:
        generated_at = datetime.fromisoformat(metadata["generated_at"].replace("Z", "+00:00"))
        expected_backend = validate_guide_document({
            **guide,
            **_backend_fields(snapshot, generated_at),
        })
    except Exception:
        raise GuideValidationError("guide_backend_provenance_rebuild_failed") from None
    for field in sorted(BACKEND_OWNED_FIELDS):
        if guide.get(field) != expected_backend.get(field):
            raise GuideValidationError("guide_" + field + "_provenance_mismatch")

    # Setup dependencies must be unique, resolvable and acyclic.
    steps = guide["setup_steps"]
    step_keys = [step["step_key"] for step in steps]
    if len(set(step_keys)) != len(step_keys) or len(set(s["step_number"] for s in steps)) != len(steps):
        raise GuideValidationError("setup_step_identity_duplicate")
    step_map = {step["step_key"]: step for step in steps}
    graph: dict[str, list[str]] = {}
    for step in steps:
        dependencies = step["depends_on"]
        if len(set(dependencies)) != len(dependencies) or any(
            dependency not in step_map or dependency == step["step_key"]
            for dependency in dependencies
        ):
            raise GuideValidationError("setup_step_dependency_invalid")
        graph[step["step_key"]] = dependencies
    visiting: set[str] = set()
    visited: set[str] = set()
    def visit(key: str) -> None:
        if key in visiting:
            raise GuideValidationError("setup_step_dependency_cycle")
        if key in visited:
            return
        visiting.add(key)
        for dependency in graph[key]:
            visit(dependency)
        visiting.remove(key)
        visited.add(key)
    for key in graph:
        visit(key)
    if [s["step_number"] for s in steps] != sorted(s["step_number"] for s in steps):
        _add_finding(findings, "setup_step_order_not_sorted", "low", "setup_steps",
                     "Setup steps are not ordered by their step_number.")

    # Material OAuth instructions must cite at least one persisted evidence claim.
    oauth = guide["oauth_configuration"]
    def require_claim_support(entries: list[dict[str, Any]], path: str, severity: str, code: str) -> None:
        for index, item in enumerate(entries):
            if not item.get("evidence_claim_keys"):
                _add_finding(
                    findings, code, severity, path + "/" + str(index),
                    "This instruction has no linked evidence claim and must not be treated as provider-confirmed.",
                )

    require_claim_support(
        [item for item in oauth["supported_flows"] if item["supported"]],
        "oauth_configuration/supported_flows", "high", "unsupported_oauth_flow",
    )
    require_claim_support(
        oauth["redirect_uri_requirements"],
        "oauth_configuration/redirect_uri_requirements", "high", "unsupported_redirect_uri_rule",
    )
    require_claim_support(
        oauth["required_scopes"],
        "oauth_configuration/required_scopes", "high", "unsupported_required_scope",
    )
    require_claim_support(
        oauth["optional_scopes"],
        "oauth_configuration/optional_scopes", "medium", "unsupported_optional_scope",
    )
    require_claim_support(
        [item for item in oauth["credentials_required"] if item["required"]],
        "oauth_configuration/credentials_required", "high", "unsupported_required_credential",
    )
    require_claim_support(
        guide["approval"]["requirements"],
        "approval/requirements", "high", "unsupported_approval_requirement",
    )
    for index, step in enumerate(guide["setup_steps"]):
        if step["action_type"] in {
            "oauth_configuration", "redirect_uri_configuration",
            "scope_configuration", "credential_generation", "approval_submission",
        } and not step["evidence_claim_keys"]:
            _add_finding(
                findings, "unsupported_setup_instruction", "medium",
                "setup_steps/" + str(index),
                "This OAuth setup instruction has no linked evidence claim.",
            )
    require_claim_support(
        guide["blockers"], "blockers", "medium", "unsupported_blocker",
    )

    required_scopes = [item["scope"] for item in guide["oauth_configuration"]["required_scopes"]]
    optional_scopes = [item["scope"] for item in guide["oauth_configuration"]["optional_scopes"]]
    if len(set(required_scopes)) != len(required_scopes) or len(set(optional_scopes)) != len(optional_scopes):
        raise GuideValidationError("oauth_scope_duplicate")
    if set(required_scopes) & set(optional_scopes):
        raise GuideValidationError("oauth_scope_required_optional_overlap")

    # Credential handling must not describe secret material as non-sensitive.
    secret_terms = ("secret", "token", "password", "private_key", "api_key")
    for index, credential in enumerate(guide["oauth_configuration"]["credentials_required"]):
        kind = credential["credential_type"].casefold()
        name = credential["display_name"].casefold()
        if any(term in kind or term in name for term in secret_terms) and not credential["sensitive"]:
            _add_finding(findings, "credential_sensitivity_mismatch", "critical",
                         "oauth_configuration/credentials_required/" + str(index),
                         "A credential that appears to be secret material is not marked sensitive.")
    if guide["managed_auth"]["availability"] == "unknown":
        _add_finding(findings, "managed_auth_availability_unknown", "medium", "managed_auth",
                     "Composio managed OAuth availability is unknown and needs confirmation.")
    if guide["readiness"]["assessment_status"] == "assessed" and guide["readiness"]["score"] is None:
        raise GuideValidationError("readiness_score_missing")

    severity_rank = {"low": 1, "medium": 2, "high": 3, "critical": 4}
    findings.sort(key=lambda item: (-severity_rank[item["severity"]], item["code"], item["path"]))
    # Prototype publication policy (approved 12 Dec 2026): once identity is
    # resolved, thin or missing evidence must not stop publication. Evidence
    # gaps stay recorded as findings (and in the guide's own unknowns), but
    # only critical findings and high findings outside the evidence-gap set
    # block. Structural and provenance violations still raise above.
    blocking = any(
        item["severity"] == "critical"
        or (item["severity"] == "high" and item["code"] not in NON_BLOCKING_EVIDENCE_GAP_CODES)
        for item in findings
    )
    return {
        "guide": guide,
        "findings": findings,
        "validation_status": "needs_review" if blocking else "valid",
        "guide_sha256": _canonical_hash(guide),
        "summary": {
            "finding_count": len(findings),
            "critical_count": sum(item["severity"] == "critical" for item in findings),
            "high_count": sum(item["severity"] == "high" for item in findings),
            "medium_count": sum(item["severity"] == "medium" for item in findings),
            "low_count": sum(item["severity"] == "low" for item in findings),
        },
    }


class GuideValidationStage:
    """Validate Stage 7's draft against the frozen guide and persisted provenance."""

    def __init__(self, repository: WorkerLeaseRepository) -> None:
        self.repository = repository

    async def execute(self, lease: WorkerLease) -> GuideValidationExecution:
        if not isinstance(lease, WorkerLease):
            raise TypeError("A valid in-memory worker lease is required.")
        attempt: dict[str, Any] | None = None
        try:
            snapshot = await asyncio.to_thread(load_guide_composition_input, self.repository, lease)
            stage7 = await asyncio.to_thread(self._load_stage7, lease)
            stage7_input = _json_object(stage7["input_json"])
            snapshot_hash = GuideCompositionStage._snapshot_fingerprint(snapshot)
            if stage7_input.get("input_snapshot_sha256") != snapshot_hash:
                raise GuideValidationError("stage7_upstream_snapshot_changed")
            guide = _json_object(stage7["output_json"]).get("guide_json")
            if not isinstance(guide, dict):
                raise GuideValidationError("stage7_guide_draft_missing")
            guide_hash = _canonical_hash(guide)
            input_payload = {
                "contract_version": INPUT_CONTRACT,
                "guide_schema_version": "1.0",
                "stage7_run_id": str(stage7["stage_run_id"]),
                "stage7_attempt_number": stage7["attempt_number"],
                "stage7_guide_sha256": guide_hash,
                "upstream_snapshot_sha256": snapshot_hash,
            }
            attempt = await asyncio.to_thread(self._begin_stage, lease, input_payload)
            if attempt.get("existing_output") is not None:
                output = attempt["existing_output"]
            else:
                try:
                    result = validate_guide_semantics(
                        guide, expected_run_id=lease.run_id, snapshot=snapshot
                    )
                except GuideValidationError as exc:
                    output = {
                        "contract_version": OUTPUT_CONTRACT,
                        "validation_status": "invalid",
                        "guide_sha256": guide_hash,
                        "findings": [],
                        "summary": {"finding_count": 0, "critical_count": 0,
                                    "high_count": 0, "medium_count": 0, "low_count": 0},
                        "error_code": str(exc),
                        "validated_stage7_run_id": str(stage7["stage_run_id"]),
                    }
                    await asyncio.to_thread(
                        self._persist_terminal, lease, attempt, "blocked", output
                    )
                    return GuideValidationExecution("blocked", output, str(exc))
                output = {
                    "contract_version": OUTPUT_CONTRACT,
                    "validation_status": result["validation_status"],
                    "guide_sha256": result["guide_sha256"],
                    "findings": result["findings"],
                    "summary": result["summary"],
                    "validated_stage7_run_id": str(stage7["stage_run_id"]),
                }
                status = "blocked" if result["validation_status"] == "needs_review" else "completed"
                await asyncio.to_thread(
                    self._persist_terminal, lease, attempt, status, output
                )
            if output.get("validation_status") == "needs_review":
                return GuideValidationExecution("needs_review", output, "validation_findings_require_review")
            if output.get("validation_status") != "valid":
                return GuideValidationExecution("blocked", output, "guide_validation_not_passed")
            return GuideValidationExecution("completed", output, "guide_validated")
        except GuideValidationError as exc:
            return GuideValidationExecution("blocked", reason=str(exc))
        except Exception:
            if attempt is not None and attempt.get("existing_output") is None:
                try:
                    failure_output = {
                        "contract_version": OUTPUT_CONTRACT,
                        "validation_status": "failed",
                        "error_code": "guide_validation_internal_error",
                        "findings": [],
                        "summary": {"finding_count": 0, "critical_count": 0,
                                    "high_count": 0, "medium_count": 0, "low_count": 0},
                    }
                    await asyncio.to_thread(
                        self._persist_terminal, lease, attempt, "failed", failure_output
                    )
                except Exception:
                    pass
            return GuideValidationExecution("failed", reason="guide_validation_internal_error")

    def _load_stage7(self, lease: WorkerLease) -> dict[str, Any]:
        with self.repository.fenced_transaction(lease) as connection:
            row = connection.execute(
                """
                SELECT id,attempt_number,status,input_json,output_json
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='guide_composition'
                ORDER BY attempt_number DESC,created_at DESC,id DESC LIMIT 1
                """,
                (lease.run_id,),
            ).fetchone()
            if row is None or row[2] != "completed":
                raise GuideValidationError("stage7_not_completed")
            stage_input = _json_object(row[3])
            stage_output = _json_object(row[4])
            if stage_output.get("contract_version") != STAGE7_OUTPUT_CONTRACT or stage_output.get("composition_status") != "completed":
                raise GuideValidationError("stage7_output_contract_invalid")
            return {
                "stage_run_id": UUID(str(row[0])),
                "attempt_number": int(row[1]),
                "input_json": stage_input,
                "output_json": stage_output,
            }

    def _begin_stage(self, lease: WorkerLease, stage_input: dict[str, Any]) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        with self.repository.fenced_transaction(lease) as connection:
            latest = connection.execute(
                """
                SELECT id,attempt_number,status,input_json,output_json,started_at
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name=%s
                ORDER BY attempt_number DESC,created_at DESC,id DESC LIMIT 1
                """,
                (lease.run_id, STAGE_NAME),
            ).fetchone()
            input_hash = _canonical_hash(stage_input)
            if latest is not None and latest[2] == "completed":
                existing_input = _json_object(latest[3])
                existing_output = _json_object(latest[4])
                if (
                    existing_input.get("input_sha256") == input_hash
                    and existing_output.get("contract_version") == OUTPUT_CONTRACT
                    and existing_output.get("validation_status") in {"valid", "needs_review", "invalid"}
                    and existing_output.get("guide_sha256") == stage_input.get("stage7_guide_sha256")
                ):
                    return {"existing_output": existing_output}
            if latest is not None and latest[2] is None and latest[5] is not None:
                stage_id = UUID(str(latest[0]))
                started = connection.execute(
                    """
                    SELECT event_id,trace_id FROM private.oauth_investigation_events
                    WHERE run_id=%s AND stage_run_id=%s AND event_type='stage.started'
                    ORDER BY sequence_number LIMIT 1
                    """,
                    (lease.run_id, stage_id),
                ).fetchone()
                if not isinstance(started, (tuple, list)) or len(started) != 2:
                    raise GuideValidationError("active_stage_start_event_missing")
                active_input = _json_object(latest[3])
                if active_input.get("input_sha256") != input_hash:
                    raise GuideValidationError("active_stage_snapshot_changed")
                return {
                    "stage_run_id": stage_id,
                    "attempt_number": int(latest[1]),
                    "trace_id": UUID(str(started[1])),
                    "started_event_id": UUID(str(started[0])),
                    "started_at": latest[5],
                    "input_json": active_input,
                }
            attempt = int(latest[1]) + 1 if latest is not None else 1
            trace_row = connection.execute(
                """
                SELECT trace_id FROM private.oauth_investigation_events
                WHERE run_id=%s ORDER BY sequence_number DESC LIMIT 1
                """,
                (lease.run_id,),
            ).fetchone()
            if not isinstance(trace_row, (tuple, list)) or len(trace_row) != 1:
                raise GuideValidationError("run_event_context_missing")
            trace_id = UUID(str(trace_row[0]))
            stored_input = {**stage_input, "input_sha256": input_hash}
            inserted = connection.execute(
                """
                INSERT INTO private.oauth_investigation_stage_runs(
                    run_id,stage_name,attempt_number,input_json,updated_at
                ) VALUES (%s,%s,%s,%s::jsonb,clock_timestamp()) RETURNING id
                """,
                (lease.run_id, STAGE_NAME, attempt,
                 json.dumps(stored_input, ensure_ascii=False, separators=(",", ":"))),
            ).fetchone()
            if not isinstance(inserted, (tuple, list)) or len(inserted) != 1:
                raise GuideValidationError("stage_row_creation_failed")
            stage_id = UUID(str(inserted[0]))
            started_id = uuid4()
            event = {
                "event_id": str(started_id), "event_version": "1.0",
                "event_type": "stage.started", "event_timestamp": _timestamp(now),
                "run_id": str(lease.run_id), "trace_id": str(trace_id),
                "stage_run_id": str(stage_id), "parent_event_id": None,
                "sequence_number": 1,
                "producer": {"producer_type": "deterministic_service",
                             "producer_name": STAGE_NAME, "producer_version": "1.0"},
                "payload": {"stage_name": STAGE_NAME, "attempt_number": attempt,
                            "execution_reason": lease.execution_mode, "started_at": _timestamp(now)},
                "artifact_refs": [], "error": None,
                "metadata": {"idempotency_key": "stage-started:" + str(stage_id)},
            }
            _, _, replayed = _append_event(connection, lease, event)
            if replayed:
                raise GuideValidationError("stage_start_event_replayed")
            return {
                "stage_run_id": stage_id, "attempt_number": attempt,
                "trace_id": trace_id, "started_event_id": started_id,
                "started_at": now, "input_json": stored_input,
            }

    def _persist_terminal(
        self, lease: WorkerLease, attempt: dict[str, Any], status: str, output: dict[str, Any]
    ) -> None:
        if status not in {"completed", "blocked", "failed"}:
            raise ValueError("Invalid Stage 8 terminal status.")
        now = datetime.now(timezone.utc)
        stage_id = attempt["stage_run_id"]
        with self.repository.fenced_transaction(lease) as connection:
            row = connection.execute(
                """
                SELECT id,status FROM private.oauth_investigation_stage_runs
                WHERE id=%s AND run_id=%s AND stage_name=%s FOR UPDATE
                """,
                (stage_id, lease.run_id, STAGE_NAME),
            ).fetchone()
            if row is None or row[1] is not None:
                raise GuideValidationError("stage_row_not_writable")
            event_type = "stage.completed" if status == "completed" else (
                "stage.blocked" if status == "blocked" else "stage.failed"
            )
            payload = {
                "stage_name": STAGE_NAME,
                "attempt_number": attempt["attempt_number"],
                "stage_status": status,
            }
            error = None
            if status == "completed":
                payload.update({
                    "started_at": _timestamp(attempt["started_at"]),
                    "completed_at": _timestamp(now),
                    "duration_ms": max(0, int((now - attempt["started_at"]).total_seconds() * 1000)),
                })
            elif status == "blocked":
                payload.update({
                    "blocking_reason": output.get("error_code") or "validation_findings_require_review",
                    "description": "The Stage 7 guide draft did not satisfy the Stage 8 publication-readiness checks.",
                })
            else:
                code = output.get("error_code") or "guide_validation_internal_error"
                payload.update({
                    "failure_reason": code,
                    "failed_at": _timestamp(now),
                    "retry_eligible": True,
                })
                error = {
                    "error_id": str(uuid4()),
                    "error_code": code,
                    "error_category": "internal_error",
                    "message": "Guide validation could not be completed.",
                    "retryable": True,
                    "retry_after_seconds": None,
                    "http_status": None,
                    "failed_component": STAGE_NAME,
                    "details": {},
                }
            event = {
                "event_id": str(uuid4()), "event_version": "1.0",
                "event_type": event_type, "event_timestamp": _timestamp(now),
                "run_id": str(lease.run_id), "trace_id": str(attempt["trace_id"]),
                "stage_run_id": str(stage_id),
                "parent_event_id": str(attempt["started_event_id"]),
                "sequence_number": 1,
                "producer": {"producer_type": "deterministic_service",
                             "producer_name": STAGE_NAME, "producer_version": "1.0"},
                "payload": payload, "artifact_refs": [], "error": error,
                "metadata": {"idempotency_key": "stage-" + status + ":" + str(stage_id)},
            }
            _append_event(connection, lease, event)
            updated = connection.execute(
                """
                UPDATE private.oauth_investigation_stage_runs
                SET output_json=%s::jsonb,updated_at=clock_timestamp()
                WHERE id=%s AND run_id=%s AND stage_name=%s
                """,
                (json.dumps(output, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                 stage_id, lease.run_id, STAGE_NAME),
            )
            if getattr(updated, "rowcount", 1) != 1:
                raise GuideValidationError("stage_row_not_writable")
