"""Read-only, lease-fenced loader for the Stage 7 composition snapshot."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from .guide_composition import GuideCompositionError
from .guide_composition_contract import (
    ApplicationIdentity,
    BrowserTestRecord,
    EvidenceClaimRecord,
    EvidenceReference,
    GuideCompositionInput,
    GuideSourceRecord,
    UpstreamStage,
)
from .lease import WorkerLease, WorkerLeaseRepository

_REQUIRED_STAGES = (
    "application_resolution",
    "documentation_discovery",
    "managed_oauth_lookup",
    "evidence_extraction",
    "test_planning",
    "browser_execution",
)


def _object(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise GuideCompositionError(f"persisted_{field}_invalid")
    return value


def _array(value: Any, field: str) -> list[Any]:
    if not isinstance(value, list):
        raise GuideCompositionError(f"persisted_{field}_invalid")
    return value


def load_guide_composition_input(
    repository: WorkerLeaseRepository,
    lease: WorkerLease,
) -> GuideCompositionInput:
    """Load and validate the authoritative Stage 1–6 snapshot.

    All reads occur in one short transaction with the current worker lease set
    in transaction-local GUCs. This function performs no writes and no network I/O.
    """
    if not isinstance(repository, WorkerLeaseRepository) or not isinstance(lease, WorkerLease):
        raise TypeError("A worker repository and current lease are required.")

    try:
        with repository.fenced_transaction(lease) as connection:
            run_row = connection.execute(
                """
                SELECT i.id,i.application_id,i.scenario_input,
                       a.canonical_name,a.canonical_domain,a.website_url,
                       a.developer_url,a.composio_toolkit_slug
                FROM private.oauth_investigation_runs r
                JOIN private.oauth_investigations i ON i.id=r.investigation_id
                LEFT JOIN private.oauth_applications a ON a.id=i.application_id
                WHERE r.id=%s AND r.investigation_id=%s
                """,
                (lease.run_id, lease.investigation_id),
            ).fetchone()
            if run_row is None:
                raise GuideCompositionError("investigation_run_not_found")
            (
                investigation_id, application_id, scenario_input,
                canonical_name, canonical_domain, website_url,
                developer_url, toolkit_slug,
            ) = run_row
            if (
                application_id is None
                or not isinstance(canonical_name, str) or not canonical_name.strip()
                or not isinstance(canonical_domain, str) or not canonical_domain.strip()
            ):
                raise GuideCompositionError("application_identity_incomplete")

            stage_rows = connection.execute(
                """
                SELECT DISTINCT ON (stage_name)
                       id,stage_name,attempt_number,status,output_json
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s
                  AND stage_name = ANY(%s)
                ORDER BY stage_name,attempt_number DESC,created_at DESC,id DESC
                """,
                (lease.run_id, list(_REQUIRED_STAGES)),
            ).fetchall()
            stages_by_name: dict[str, UpstreamStage] = {}
            for row in stage_rows:
                stage_id, stage_name, attempt_number, status, output_json = row
                if stage_name not in _REQUIRED_STAGES or stage_name in stages_by_name:
                    raise GuideCompositionError("upstream_stage_selection_invalid")
                if status not in {"completed", "needs_review", "blocked", "failed", "skipped"}:
                    raise GuideCompositionError("upstream_stage_not_terminal")
                output = _object(output_json, f"{stage_name}_output") if output_json is not None else {}
                stages_by_name[stage_name] = UpstreamStage(
                    run_id=lease.run_id,
                    stage_name=stage_name,
                    stage_run_id=UUID(str(stage_id)),
                    attempt_number=attempt_number,
                    status=status,
                    output_json=output,
                )
            if set(stages_by_name) != set(_REQUIRED_STAGES):
                raise GuideCompositionError("upstream_stage_missing")
            stages = [stages_by_name[name] for name in _REQUIRED_STAGES]

            source_rows = connection.execute(
                """
                SELECT gs.id,gs.investigation_id,gs.run_id,gs.stage_run_id,
                       s.stage_name,gs.source_url,gs.canonical_url,gs.title,
                       gs.source_authority,gs.retrieval_status,gs.retrieved_at,
                       gs.content_hash,gs.content_excerpt,gs.metadata
                FROM private.oauth_guide_sources gs
                JOIN private.oauth_investigation_stage_runs s
                  ON s.id=gs.stage_run_id AND s.run_id=gs.run_id
                WHERE gs.investigation_id=%s AND gs.run_id=%s
                  AND gs.stage_run_id = ANY(%s)
                ORDER BY gs.created_at,gs.id
                """,
                (lease.investigation_id, lease.run_id,
                 [stage.stage_run_id for stage in stages]),
            ).fetchall()
            sources = [
                GuideSourceRecord(
                    id=UUID(str(row[0])), investigation_id=UUID(str(row[1])),
                    run_id=UUID(str(row[2])),
                    stage_run_id=UUID(str(row[3])) if row[3] is not None else None,
                    stage_name=row[4], source_url=row[5], canonical_url=row[6],
                    title=row[7], source_authority=row[8], retrieval_status=row[9],
                    retrieved_at=row[10], content_hash=row[11], content_excerpt=row[12],
                    metadata=_object(row[13], "source_metadata"),
                )
                for row in source_rows
            ]

            claim_rows = connection.execute(
                """
                SELECT id,investigation_id,run_id,stage_run_id,test_run_id,
                       claim_key,claim_text,contradiction_group,evidence_level,
                       confidence,verification,source_refs,observed_at,metadata
                FROM private.oauth_evidence_claims
                WHERE investigation_id=%s AND run_id=%s AND stage_run_id=%s
                ORDER BY created_at,id
                """,
                (lease.investigation_id, lease.run_id,
                 stages_by_name["evidence_extraction"].stage_run_id),
            ).fetchall()
            claims = []
            for row in claim_rows:
                refs = _array(row[11], "claim_source_refs")
                claims.append(EvidenceClaimRecord(
                    id=UUID(str(row[0])), investigation_id=UUID(str(row[1])),
                    run_id=UUID(str(row[2])), stage_run_id=UUID(str(row[3])),
                    test_run_id=UUID(str(row[4])) if row[4] is not None else None,
                    claim_key=row[5], claim_text=row[6], contradiction_group=row[7],
                    evidence_level=row[8], confidence=row[9], verification=row[10],
                    source_refs=[
                        EvidenceReference.model_validate(_object(ref, "claim_source_ref"))
                        for ref in refs
                    ],
                    observed_at=row[12], metadata=_object(row[13], "claim_metadata"),
                ))

            test_rows = connection.execute(
                """
                SELECT id,investigation_id,run_id,stage_run_id,test_name,test_type,
                       status,test_plan,execution_result,assertions,artifacts,
                       browser_metadata,started_at,completed_at
                FROM private.oauth_test_runs
                WHERE investigation_id=%s AND run_id=%s AND stage_run_id=%s
                ORDER BY created_at,id
                """,
                (
                    lease.investigation_id,
                    lease.run_id,
                    stages_by_name["test_planning"].stage_run_id,
                ),
            ).fetchall()
            tests = [
                BrowserTestRecord(
                    id=UUID(str(row[0])), investigation_id=UUID(str(row[1])),
                    run_id=UUID(str(row[2])), stage_run_id=UUID(str(row[3])),
                    test_name=row[4], test_type=row[5], status=row[6],
                    test_plan=_object(row[7], "test_plan"),
                    execution_result=_object(row[8], "test_execution_result"),
                    assertions=_array(row[9], "test_assertions"),
                    artifacts=_array(row[10], "test_artifacts"),
                    browser_metadata=_object(row[11], "test_browser_metadata"),
                    started_at=row[12], completed_at=row[13],
                )
                for row in test_rows
            ]

        try:
            return GuideCompositionInput(
                investigation_id=UUID(str(investigation_id)),
                run_id=lease.run_id,
                application=ApplicationIdentity(
                    application_id=UUID(str(application_id)),
                    canonical_name=canonical_name,
                    canonical_domain=canonical_domain,
                    website_url=website_url,
                    developer_url=developer_url,
                    composio_toolkit_slug=toolkit_slug,
                ),
                scenario_input=_object(scenario_input, "scenario_input"),
                stages=stages,
                sources=sources,
                claims=claims,
                tests=tests,
            )
        except Exception:
            raise GuideCompositionError("composition_input_invalid") from None
    except GuideCompositionError:
        raise
    except Exception:
        # Do not leak SQL, row contents, connection strings, or provider data.
        raise GuideCompositionError("composition_snapshot_load_failed") from None
