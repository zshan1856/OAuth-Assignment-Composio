"""Lease-fenced Application Resolution stage persistence.

The stage is deliberately deterministic. Existing records are reusable only
when their stored evidence satisfies the approved domain.v1 policy. A trusted
official-identity verifier may be injected by a later deterministic discovery
component; an LLM or user-submitted URL is never such a verifier.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import inspect
import re
import time
from typing import Any, Awaitable, Callable, Iterable
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from ..api1_input_classification import classify_application_input
from ..identity_resolution import (
    IdentityEvidence,
    resolve_official_domain,
)
from .lease import WorkerLease, WorkerLeaseRepository
from .specialized_agent_contracts import (
    build_agent_failure_assessment,
    validate_agent_envelope,
    validate_application_resolution_proposal,
)
from .safe_http import SourceFetchBudget, WorkerFetchError, fetch_https_url


STAGE_NAME = "application_resolution"
INPUT_CONTRACT = "application_resolution.input.v1"
OUTPUT_CONTRACT = "application_resolution.output.v1"
IDENTITY_POLICY = "domain.v1"
PRODUCER = {
    "producer_type": "deterministic_service",
    "producer_name": "application_resolution",
    "producer_version": "1.0",
}
_NAME_SPACE = re.compile(r"\s+")



def _compact_name(value: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", normalize_application_name(value).casefold())

class ApplicationResolutionError(RuntimeError):
    """A stable internal failure in the Application Resolution stage."""


@dataclass(frozen=True)
class VerifiedApplicationIdentity:
    """Output contract for a trusted deterministic official-identity verifier.

    This value must be constructed only after independent official evidence has
    been verified. Do not construct it from an LLM response, a submitted name,
    a submitted URL alone, or Composio toolkit metadata alone.
    """

    canonical_name: str
    website_url: str
    evidence: tuple[dict[str, Any], ...]
    developer_url: str | None = None
    composio_toolkit_slug: str | None = None
    aliases: tuple[str, ...] = ()
    application_variants: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class ResolutionExecution:
    status: str
    application_id: UUID | None
    review_id: UUID | None
    reason: str


def normalize_application_name(value: str) -> str:
    """Conservative name lookup normalization; never used as identity proof."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Application name must be a non-empty string.")
    return _NAME_SPACE.sub(" ", value.strip()).casefold()


def _bare_host(host: Any) -> str:
    host = str(host or "").casefold().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def _app_matches_submitted_url(app_domain: Any, fetch_observation: dict[str, Any] | None) -> bool:
    """True unless the user gave a URL and the app lives on an unrelated domain.

    The submitted host and the host it redirects to both count, and a parent or
    subdomain relationship is a match (salesforce.com/in -> www.salesforce.com).
    """
    if not isinstance(fetch_observation, dict):
        return True
    submitted = []
    for key in ("requested_url", "final_url"):
        value = fetch_observation.get(key)
        if isinstance(value, str) and value:
            try:
                submitted.append(_bare_host(urlsplit(value).hostname))
            except ValueError:
                continue
    submitted.append(_bare_host(fetch_observation.get("final_host")))
    submitted = [host for host in submitted if host]
    domain = _bare_host(app_domain)
    if not submitted or not domain:
        return True
    return any(
        host == domain or host.endswith("." + domain) or domain.endswith("." + host)
        for host in submitted
    )


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: datetime) -> str:
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")

def _sanitize_fetch_observation(value: dict[str, Any] | None) -> dict[str, Any] | None:
    """Persist fetch diagnostics without URL paths, queries, or fragments."""
    if not isinstance(value, dict):
        return None

    def host_only(raw: Any) -> str | None:
        if not isinstance(raw, str) or not raw.strip():
            return None
        try:
            return (urlsplit(raw).hostname or "").casefold() or None
        except ValueError:
            return None

    sanitized: dict[str, Any] = {}
    requested_host = host_only(value.get("requested_url"))
    final_host = host_only(value.get("final_url"))
    if requested_host:
        sanitized["requested_host"] = requested_host
    if final_host:
        sanitized["final_host"] = final_host
    for key in ("http_status", "content_type", "reachable", "verification_status"):
        if key in value:
            item = value[key]
            if item is None or isinstance(item, (str, int, float, bool)):
                sanitized[key] = item
    return sanitized



def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict):
        raise ApplicationResolutionError("A persisted JSON object is invalid.")
    return value


def _identity_evidence_from_metadata(value: Any) -> list[IdentityEvidence]:
    if not isinstance(value, list):
        return []
    result: list[IdentityEvidence] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        try:
            result.append(
                IdentityEvidence(
                    evidence_type=item["evidence_type"],
                    source_authority=item["source_authority"],
                    verification_status=item["verification_status"],
                    supports=item["supports"],
                    observed_value=item["observed_value"],
                    relationship=item["relationship"],
                )
            )
        except (KeyError, TypeError):
            continue
    return result


def _validate_evidence_records(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate the persisted identity-evidence record shape and trust fields."""
    result: list[dict[str, Any]] = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ValueError("Identity evidence entries must be JSON objects.")
        required = {
            "evidence_id",
            "evidence_type",
            "source_url",
            "source_title",
            "source_authority",
            "verification_status",
            "supports",
            "observed_value",
            "relationship",
            "retrieved_at",
            "content_hash",
            "notes",
        }
        if not required.issubset(record):
            raise ValueError("Identity evidence entry is missing required fields.")
        for key in (
            "evidence_id",
            "evidence_type",
            "source_url",
            "source_title",
            "source_authority",
            "verification_status",
            "supports",
            "observed_value",
            "relationship",
            "retrieved_at",
            "notes",
        ):
            if not isinstance(record[key], str) or not record[key].strip():
                raise ValueError("Identity evidence string fields must be non-empty.")
        if record["source_authority"] not in {"official", "third_party", "community", "unknown"}:
            raise ValueError("Identity evidence authority is invalid.")
        if record["verification_status"] not in {
            "verified", "not_verified", "conflicting", "inaccessible", "not_applicable"
        }:
            raise ValueError("Identity evidence verification status is invalid.")
        if record["content_hash"] is not None and not isinstance(record["content_hash"], str):
            raise ValueError("Identity evidence content_hash must be a string or null.")
        result.append(dict(record))
    return result


def _event(
    *,
    lease: WorkerLease,
    trace_id: UUID,
    event_type: str,
    payload: dict[str, Any],
    idempotency_key: str,
    stage_run_id: UUID | None = None,
    parent_event_id: UUID | None = None,
    event_id: UUID | None = None,
    timestamp: datetime | None = None,
) -> dict[str, Any]:
    occurred_at = timestamp or _utc_now()
    return {
        "event_id": str(event_id or uuid4()),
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


def _append_event(connection: Any, lease: WorkerLease, event: dict[str, Any]) -> tuple[UUID, int, bool]:
    row = connection.execute(
        """
        SELECT event_id, sequence_number, replayed
        FROM private.oauth_append_event(%s::jsonb, %s, %s, %s)
        """,
        (
            json.dumps(event, ensure_ascii=False, separators=(",", ":")),
            lease_worker_id(connection),
            lease.lease_generation,
            lease.lease_capability,
        ),
    ).fetchone()
    if not isinstance(row, (tuple, list)) or len(row) != 3:
        raise ApplicationResolutionError("The event append operation returned an invalid result.")
    return UUID(str(row[0])), int(row[1]), bool(row[2])


def lease_worker_id(connection: Any) -> str:
    """Read the transaction-local worker ID set by WorkerLeaseRepository."""
    row = connection.execute("SELECT current_setting('oauth.worker_id', true)").fetchone()
    if not row or not isinstance(row[0], str) or not row[0]:
        raise ApplicationResolutionError("Worker lease context is unavailable.")
    return row[0]


class ApplicationResolutionStage:
    """Persist one Application Resolution attempt under the current worker lease.

    The optional identity_verifier is a deterministic trust boundary. It receives
    the original submission and bounded fetch metadata, and may return a
    VerifiedApplicationIdentity only after independent official evidence checks.
    No verifier is configured by default, so unsupported new identities go to
    review rather than being guessed.
    """

    def __init__(
        self,
        repository: WorkerLeaseRepository,
        *,
        identity_verifier: Callable[[dict[str, Any]], VerifiedApplicationIdentity | None | Awaitable[VerifiedApplicationIdentity | None]] | None = None,
        fetcher: Callable[..., Any] = fetch_https_url,
        agent_client: Callable[[str, dict[str, Any]], Any] | None = None,
    ) -> None:
        self.repository = repository
        self.identity_verifier = identity_verifier
        self.fetcher = fetcher
        self.agent_client = agent_client

    async def __call__(self, lease: WorkerLease) -> None:
        await self.execute(lease)

    async def execute(self, lease: WorkerLease) -> ResolutionExecution:
        if not isinstance(lease, WorkerLease):
            raise TypeError("A valid in-memory worker lease is required.")

        snapshot = await asyncio.to_thread(self._read_snapshot, lease)
        submitted_url = snapshot["submitted_url"]
        review_response = snapshot.get("review_response")
        review_summary = (
            review_response.get("resolution_summary")
            if isinstance(review_response, dict) else None
        )
        submitted_choices = (
            review_response.get("submitted_inputs", {})
            if isinstance(review_response, dict) else {}
        )
        is_none_of_these = (
            isinstance(submitted_choices, dict)
            and submitted_choices.get("application_choice") == "none_of_these"
        )
        # A review-supplied homepage is a new untrusted candidate. It takes
        # precedence over the original homepage for this verification attempt;
        # the original submission remains unchanged in the stage input.
        if is_none_of_these:
            fetch_target = None
            if isinstance(review_summary, str):
                try:
                    review_classification = classify_application_input(review_summary)
                    if review_classification.kind == "url":
                        fetch_target = review_classification.normalized_url
                except ValueError:
                    fetch_target = None
        else:
            fetch_target = submitted_url
        agent_assessment: dict[str, Any] = {
            "status": "not_configured",
            "limitations": ["application_resolver_agent_not_configured"],
        }
        if self.agent_client is not None:
            try:
                candidate_ids = {
                    item["application_id"] for item in snapshot["candidate_applications"]
                }
                raw_agent = await self.agent_client("application_resolver", {
                    "contract_version": "application_resolution.agent_input.v1",
                    "submitted_input": snapshot["submitted_input"],
                    "submitted_url": snapshot["submitted_url"],
                    "scenario_input": snapshot["scenario_input"],
                    "candidates": [
                        {
                            "application_id": item["application_id"],
                            "canonical_name": item["canonical_name"],
                            "normalized_name": item["normalized_name"],
                            "canonical_domain": item["canonical_domain"],
                            "aliases": item["aliases"],
                        }
                        for item in snapshot["candidate_applications"]
                    ],
                })
                envelope = validate_agent_envelope(
                    raw_agent,
                    contract_version="agent.output.v1",
                    agent_name="application_resolver",
                )
                agent_assessment = {
                    "status": envelope.status,
                    "limitations": list(envelope.limitations),
                    "review_questions": list(envelope.review_questions),
                }
                if envelope.status in {"completed", "partial", "needs_review"}:
                    proposal = validate_application_resolution_proposal(
                        envelope.result, candidate_ids=candidate_ids
                    )
                    agent_assessment["proposal"] = proposal.model_dump(mode="json")
            except Exception as exc:
                # The agent is advisory; a failed or invalid proposal cannot
                # weaken deterministic identity verification or block review.
                agent_assessment = build_agent_failure_assessment("application_resolver", exc)

        # Share one bounded fetch budget across the submitted URL and all
        # independently verified homepage/documentation fetches.
        fetch_budget = SourceFetchBudget()
        fetch_result = None
        fetch_observation: dict[str, Any] | None = None
        if fetch_target:
            try:
                fetch_result = await self.fetcher(
                    fetch_target,
                    budget=fetch_budget,
                )
                final_host = urlsplit(fetch_result.final_url).hostname or ""
                fetch_observation = {
                    "requested_url": fetch_target,
                    "final_url": fetch_result.final_url,
                    "final_host": final_host,
                    "http_status": fetch_result.status_code,
                    "content_type": fetch_result.headers.get("content-type"),
                    "reachable": 200 <= fetch_result.status_code < 400,
                    "verification_status": "not_verified",
                }
            except (WorkerFetchError, ValueError, OSError, TimeoutError):
                fetch_observation = {
                    "requested_url": fetch_target,
                    "reachable": False,
                    "verification_status": "not_verified",
                }

        identity_diagnostics: dict[str, Any] = {}
        verifier_context = {
            **snapshot,
            "fetch_observation": fetch_observation,
            "fetch_result": fetch_result,
            "fetch_budget": fetch_budget,
            "review_response": review_response,
            "verification_homepage_url": fetch_target,
            "diagnostics_callback": lambda value: identity_diagnostics.update(value)
            if isinstance(value, dict) else None,
        }
        verified_identity = None
        if self.identity_verifier is not None:
            verified_identity = self.identity_verifier(verifier_context)
            if inspect.isawaitable(verified_identity):
                verified_identity = await verified_identity
            if verified_identity is not None and not isinstance(
                verified_identity, VerifiedApplicationIdentity
            ):
                raise ApplicationResolutionError(
                    "The deterministic identity verifier returned an invalid result."
                )

        return await asyncio.to_thread(
            self._persist_resolution,
            lease,
            snapshot,
            fetch_observation,
            verified_identity,
            agent_assessment,
            identity_diagnostics,
        )

    def _read_snapshot(self, lease: WorkerLease) -> dict[str, Any]:
        with self.repository.fenced_transaction(lease) as connection:
            run = connection.execute(
                """
                SELECT r.investigation_id, r.run_number, r.execution_mode,
                       i.submitted_input, i.submitted_url, i.scenario_input,
                       i.application_id
                FROM private.oauth_investigation_runs r
                JOIN private.oauth_investigations i ON i.id=r.investigation_id
                WHERE r.id=%s
                FOR UPDATE OF r, i
                """,
                (lease.run_id,),
            ).fetchone()
            if run is None:
                raise ApplicationResolutionError("The leased investigation run was not found.")
            investigation_id, run_number, execution_mode, submitted_input, submitted_url, scenario_input, current_application_id = run
            if not isinstance(submitted_input, str) or not submitted_input.strip():
                raise ApplicationResolutionError("The submitted application input is invalid.")
            scenario = _json_object(scenario_input)
            normalized_name = normalize_application_name(submitted_input)
            candidates = connection.execute(
                """
                SELECT id, canonical_name, normalized_name, identity_key,
                       canonical_domain, website_url, developer_url,
                       composio_toolkit_slug, aliases, metadata
                FROM private.oauth_applications
                WHERE lower(normalized_name)=lower(%s)
                   OR EXISTS (
                     SELECT 1
                     FROM jsonb_array_elements(aliases) AS alias(value)
                     WHERE jsonb_typeof(alias.value)='string'
                       AND lower(alias.value #>> '{}')=lower(%s)
                   )
                ORDER BY canonical_name, id
                LIMIT 20
                """,
                (normalized_name, submitted_input.strip()),
            ).fetchall()
            candidate_records = []
            for row in candidates:
                candidate_records.append(
                    {
                        "application_id": str(row[0]),
                        "canonical_name": row[1],
                        "normalized_name": row[2],
                        "identity_key": row[3],
                        "canonical_domain": row[4],
                        "website_url": row[5],
                        "developer_url": row[6],
                        "composio_toolkit_slug": row[7],
                        "aliases": row[8] if isinstance(row[8], list) else [],
                        "metadata": _json_object(row[9]),
                    }
                )
            review_state_row = connection.execute(
                """
                SELECT review_state
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name=%s
                ORDER BY attempt_number DESC
                LIMIT 1
                """,
                (lease.run_id, STAGE_NAME),
            ).fetchone()
            review_response = None
            if review_state_row is not None:
                review_state = _json_object(review_state_row[0])
                for review in review_state.get("reviews", []):
                    if review.get("review_type") == "application_identity" and review.get("status") == "completed":
                        response = review.get("response")
                        if isinstance(response, dict):
                            review_response = response
            trace_row = connection.execute(
                """
                SELECT trace_id
                FROM private.oauth_investigation_events
                WHERE run_id=%s
                ORDER BY sequence_number
                LIMIT 1
                """,
                (lease.run_id,),
            ).fetchone()
            if trace_row is None:
                raise ApplicationResolutionError("The investigation trace context is missing.")
            return {
                "investigation_id": UUID(str(investigation_id)),
                "run_number": int(run_number),
                "execution_mode": execution_mode,
                "submitted_input": submitted_input,
                "submitted_url": submitted_url,
                "scenario_input": scenario,
                "current_application_id": UUID(str(current_application_id)) if current_application_id else None,
                "normalized_name": normalized_name,
                "candidate_applications": candidate_records,
                "trace_id": UUID(str(trace_row[0])),
                "review_response": review_response,
            }

    def _persist_resolution(
        self,
        lease: WorkerLease,
        snapshot: dict[str, Any],
        fetch_observation: dict[str, Any] | None,
        verified_identity: VerifiedApplicationIdentity | None,
        agent_assessment: dict[str, Any] | None = None,
        identity_diagnostics: dict[str, Any] | None = None,
    ) -> ResolutionExecution:
        persisted_fetch_observation = _sanitize_fetch_observation(fetch_observation)
        started = time.monotonic()
        with self.repository.fenced_transaction(lease) as connection:
            run = connection.execute(
                """
                SELECT r.investigation_id, r.execution_mode, r.status,
                       r.worker_id, r.lease_generation, r.lease_expires_at,
                       i.application_id
                FROM private.oauth_investigation_runs r
                JOIN private.oauth_investigations i ON i.id=r.investigation_id
                WHERE r.id=%s
                FOR UPDATE OF r, i
                """,
                (lease.run_id,),
            ).fetchone()
            if run is None or UUID(str(run[0])) != snapshot["investigation_id"]:
                raise ApplicationResolutionError("The leased investigation context changed.")
            if run[2] != "running" or run[3] != lease_worker_id(connection):
                raise ApplicationResolutionError("The worker no longer owns this investigation run.")
            if int(run[4]) != lease.lease_generation or run[5] <= _utc_now():
                raise ApplicationResolutionError("The worker lease is no longer current.")

            trace_id = snapshot["trace_id"]
            existing_started = connection.execute(
                """
                SELECT event_id
                FROM private.oauth_investigation_events
                WHERE run_id=%s AND event_type='investigation.started'
                ORDER BY sequence_number
                LIMIT 1
                """,
                (lease.run_id,),
            ).fetchone()
            if existing_started is None:
                _append_event(
                    connection,
                    lease,
                    _event(
                        lease=lease,
                        trace_id=trace_id,
                        event_type="investigation.started",
                        payload={"execution_mode": snapshot["execution_mode"]},
                        idempotency_key=f"investigation-started:{lease.run_id}",
                    ),
                )

            stage_row = connection.execute(
                """
                SELECT id, attempt_number, status, started_at, input_json
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name=%s
                ORDER BY attempt_number DESC
                LIMIT 1
                FOR UPDATE
                """,
                (lease.run_id, STAGE_NAME),
            ).fetchone()

            if stage_row is not None and stage_row[2] is None and stage_row[3] is not None:
                stage_run_id = UUID(str(stage_row[0]))
                attempt_number = int(stage_row[1])
                started_at = stage_row[3]
                stage_input = _json_object(stage_row[4])
                started_event = connection.execute(
                    """
                    SELECT event_id
                    FROM private.oauth_investigation_events
                    WHERE run_id=%s AND stage_run_id=%s AND event_type='stage.started'
                    ORDER BY sequence_number
                    LIMIT 1
                    """,
                    (lease.run_id, stage_run_id),
                ).fetchone()
                if started_event is None:
                    raise ApplicationResolutionError("An active stage is missing its start event.")
                stage_started_event_id = UUID(str(started_event[0]))
            elif stage_row is not None and stage_row[2] == "completed":
                output = connection.execute(
                    """
                    SELECT output_json FROM private.oauth_investigation_stage_runs
                    WHERE id=%s
                    """,
                    (stage_row[0],),
                ).fetchone()
                output_json = _json_object(output[0]) if output and output[0] else {}
                return ResolutionExecution(
                    status="resolved",
                    application_id=UUID(str(output_json["application_id"])),
                    review_id=None,
                    reason=output_json.get("resolution_reason", "already_resolved"),
                )
            else:
                attempt_number = 1 if stage_row is None else int(stage_row[1]) + 1
                started_at = _utc_now()
                stage_input = {
                    "contract_version": INPUT_CONTRACT,
                    "submitted_input": snapshot["submitted_input"],
                    "submitted_url": snapshot["submitted_url"],
                    "scenario_input": snapshot["scenario_input"],
                    "candidate_applications": [
                        {
                            "application_id": item["application_id"],
                            "canonical_name": item["canonical_name"],
                            "normalized_name": item["normalized_name"],
                            "identity_key": item["identity_key"],
                            "canonical_domain": item["canonical_domain"],
                        }
                        for item in snapshot["candidate_applications"]
                    ],
                    "identity_policy_version": IDENTITY_POLICY,
                }
                stage_insert = connection.execute(
                    """
                    INSERT INTO private.oauth_investigation_stage_runs
                        (run_id,stage_name,attempt_number,input_json,updated_at)
                    VALUES (%s,%s,%s,%s::jsonb,clock_timestamp())
                    RETURNING id
                    """,
                    (
                        lease.run_id,
                        STAGE_NAME,
                        attempt_number,
                        json.dumps(stage_input, ensure_ascii=False, separators=(",", ":")),
                    ),
                ).fetchone()
                if stage_insert is None:
                    raise ApplicationResolutionError("The application-resolution stage row was not created.")
                stage_run_id = UUID(str(stage_insert[0]))
                start_event = _event(
                    lease=lease,
                    trace_id=trace_id,
                    event_type="stage.started",
                    stage_run_id=stage_run_id,
                    payload={
                        "stage_name": STAGE_NAME,
                        "attempt_number": attempt_number,
                        "execution_reason": (
                            "initial" if snapshot["execution_mode"] == "initial"
                            else "resume" if snapshot["execution_mode"] == "resume"
                            else "retry"
                        ),
                        "started_at": _timestamp(started_at),
                    },
                    idempotency_key=f"stage-started:{stage_run_id}",
                    timestamp=started_at,
                )
                stage_started_event_id, _, replayed = _append_event(connection, lease, start_event)
                if replayed:
                    raise ApplicationResolutionError("A new stage start event unexpectedly replayed.")

            # Re-read candidates while holding the run lock. This is the authority
            # for candidate reuse; the earlier snapshot is only a discovery hint.
            candidate_rows = connection.execute(
                """
                SELECT id, canonical_name, normalized_name, identity_key,
                       canonical_domain, website_url, developer_url,
                       composio_toolkit_slug, aliases, metadata
                FROM private.oauth_applications
                WHERE lower(normalized_name)=lower(%s)
                   OR EXISTS (
                     SELECT 1 FROM jsonb_array_elements(aliases) AS alias(value)
                     WHERE jsonb_typeof(alias.value)='string'
                       AND lower(alias.value #>> '{}')=lower(%s)
                   )
                ORDER BY canonical_name, id
                LIMIT 20
                """,
                (snapshot["normalized_name"], snapshot["submitted_input"].strip()),
            ).fetchall()
            candidates = [
                {
                    "id": UUID(str(row[0])),
                    "canonical_name": row[1],
                    "normalized_name": row[2],
                    "identity_key": row[3],
                    "canonical_domain": row[4],
                    "website_url": row[5],
                    "developer_url": row[6],
                    "composio_toolkit_slug": row[7],
                    "aliases": row[8] if isinstance(row[8], list) else [],
                    "metadata": _json_object(row[9]),
                }
                for row in candidate_rows
            ]

            verified_existing: list[dict[str, Any]] = []
            for candidate in candidates:
                metadata = candidate["metadata"]
                if metadata.get("identity_policy_version") != IDENTITY_POLICY:
                    continue
                decision = resolve_official_domain(
                    _identity_evidence_from_metadata(metadata.get("identity_evidence"))
                )
                if (
                    decision.status == "resolved"
                    and candidate["canonical_domain"] == decision.canonical_domain
                    and candidate["identity_key"] == decision.identity_key
                ):
                    try:
                        _validate_evidence_records(metadata.get("identity_evidence", []))
                    except ValueError:
                        continue
                    verified_existing.append(candidate)

            # A completed API 9 response is a user choice, not identity proof.
            # It narrows the candidate set, after which stored official evidence
            # is re-read and revalidated under this lease before any link is made.
            review_response = snapshot.get("review_response")
            submitted_choices = (
                review_response.get("submitted_inputs", {})
                if isinstance(review_response, dict) else {}
            )
            selected_choice = (
                submitted_choices.get("application_choice")
                if isinstance(submitted_choices, dict) else None
            )
            candidate_selection_valid = True
            candidates_for_resolution = candidates
            if verified_identity is not None and selected_choice is None:
                # The verified official site is the identity; the typed name is
                # only a lookup hint. A name match on another domain (or an
                # older unverified row) must not block a run for this site.
                def _bare(host: str) -> str:
                    host = (host or "").casefold().rstrip(".")
                    return host[4:] if host.startswith("www.") else host

                verified_host = _bare(urlsplit(verified_identity.website_url).hostname or "")
                candidates_for_resolution = [
                    item for item in candidates
                    if _bare(item["canonical_domain"]) == verified_host
                    and item in verified_existing
                ]
            if selected_choice == "none_of_these":
                candidates_for_resolution = []
            elif selected_choice is not None:
                selected = [
                    item for item in candidates
                    if str(item["id"]) == selected_choice
                ]
                if len(selected) == 1:
                    candidates_for_resolution = selected
                else:
                    candidate_selection_valid = False

            application_id: UUID | None = None
            identity_evidence: list[dict[str, Any]] = []
            resolution_method: str | None = None
            resolution_reason: str

            selected_verified = [
                item for item in verified_existing
                if item in candidates_for_resolution
            ]
            if not candidate_selection_valid:
                resolution_reason = "conflicting_identity_evidence"
            elif len(candidates_for_resolution) == 1 and len(selected_verified) == 1:
                candidate = selected_verified[0]
                if snapshot["current_application_id"] not in (None, candidate["id"]):
                    resolution_reason = "conflicting_identity_evidence"
                else:
                    application_id = candidate["id"]
                    resolution_method = (
                        "human_confirmed_verified_domain"
                        if selected_choice is not None else "verified_domain_match"
                    )
                    resolution_reason = "existing_application_reused"
                    identity_evidence = list(candidate["metadata"]["identity_evidence"])
                    refreshed = self._refresh_missing_developer_url(
                        connection, candidate, verified_identity
                    )
                    if refreshed is not None:
                        identity_evidence = refreshed
            elif (
                len(candidates_for_resolution) == 0
                and verified_identity is not None
                and snapshot["current_application_id"] is None
            ):
                application_id, identity_evidence, resolution_reason = self._create_or_reuse_verified(
                    connection,
                    verified_identity,
                )
                if application_id is not None:
                    resolution_method = (
                        "verified_domain_match"
                        if "reused" in resolution_reason else "verified_domain_new_application"
                    )
            elif len(candidates_for_resolution) > 1:
                resolution_reason = "ambiguous_application"
            elif verified_identity is not None:
                # A trusted new identity conflicts with an existing name/alias
                # candidate. Do not silently replace or merge the canonical row.
                resolution_reason = "conflicting_identity_evidence"
            else:
                resolution_reason = "insufficient_identity_evidence"

            if (
                application_id is not None
                and selected_choice is None
                and not _app_matches_submitted_url(
                    self._canonical_application(connection, application_id).get("canonical_domain"),
                    fetch_observation,
                )
            ):
                # Safety net: the URL is the identity, and the verifier already
                # resolves it even when the typed name names another product.
                # Only if the URL itself could not be confirmed would a name
                # match on another site remain; never publish that app's guide.
                application_id = None
                resolution_method = None
                identity_evidence = []
                resolution_reason = "conflicting_identity_evidence"

            if application_id is not None:
                current = connection.execute(
                    """
                    SELECT application_id FROM private.oauth_investigations
                    WHERE id=%s FOR UPDATE
                    """,
                    (snapshot["investigation_id"],),
                ).fetchone()
                if current is None:
                    raise ApplicationResolutionError("The owning investigation was not found.")
                if current[0] not in (None, application_id):
                    application_id = None
                    resolution_method = None
                    resolution_reason = "conflicting_identity_evidence"
                else:
                    connection.execute(
                        """
                        UPDATE private.oauth_investigations
                        SET application_id=%s,updated_at=clock_timestamp()
                        WHERE id=%s
                        """,
                        (application_id, snapshot["investigation_id"]),
                    )

            if application_id is not None:
                output = {
                    "contract_version": OUTPUT_CONTRACT,
                    "resolution_status": "resolved",
                    "resolution_method": resolution_method,
                    "application_id": str(application_id),
                    "identity_key": self._identity_key_for_application(connection, application_id),
                    "canonical_application": self._canonical_application(connection, application_id),
                    "identity_evidence": identity_evidence,
                    "resolution_reason": resolution_reason,
                    "review_id": None,
                    "agent_assessment": agent_assessment or {"status": "not_configured"},
                    "fetch_observation": persisted_fetch_observation,
                    "identity_diagnostics": identity_diagnostics or {},
                }
                completed_at = _utc_now()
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
                duration_ms = max(0, int((time.monotonic() - started) * 1000))
                _append_event(
                    connection,
                    lease,
                    _event(
                        lease=lease,
                        trace_id=trace_id,
                        event_type="stage.completed",
                        stage_run_id=stage_run_id,
                        parent_event_id=stage_started_event_id,
                        payload={
                            "stage_name": STAGE_NAME,
                            "attempt_number": attempt_number,
                            "stage_status": "completed",
                            "started_at": _timestamp(started_at),
                            "completed_at": _timestamp(completed_at),
                            "duration_ms": duration_ms,
                        },
                        idempotency_key=f"stage-completed:{stage_run_id}",
                        timestamp=completed_at,
                    ),
                )
                return ResolutionExecution(
                    status="resolved",
                    application_id=application_id,
                    review_id=None,
                    reason=resolution_reason,
                )

            review_id = uuid4()
            options = [
                {
                    "value": str(item["id"]),
                    "label": (
                        f"{item['canonical_name']} ({item['canonical_domain']})"
                        if item["canonical_domain"]
                        else item["canonical_name"]
                    ),
                }
                for item in candidates
            ]
            options.append(
                {
                    "value": "none_of_these",
                    "label": "None of these — provide the official website",
                }
            )
            description = (
                "We could not establish one unambiguous application identity from verified official evidence. "
                "Please select the intended application or provide its official website."
            )
            review_payload = {
                "review_id": str(review_id),
                "review_type": "application_identity",
                "reason_code": resolution_reason,
                "title": "Confirm the application identity",
                "description": description,
                "requested_action": "Select the correct application or provide additional identifying information.",
                "blocking_scope": "stage",
                "can_continue_without_resolution": False,
                "required_inputs": [
                    {
                        "input_key": "application_choice",
                        "input_type": "single_select",
                        "label": "Which application did you mean?",
                        "required": True,
                        "options": options,
                    }
                ],
                "created_at": _timestamp(_utc_now()),
            }
            review_event_id, _, review_replayed = _append_event(
                connection,
                lease,
                _event(
                    lease=lease,
                    trace_id=trace_id,
                    event_type="review.required",
                    stage_run_id=stage_run_id,
                    payload=review_payload,
                    idempotency_key=f"application-identity-review:{review_id}",
                ),
            )
            output = {
                "contract_version": OUTPUT_CONTRACT,
                "resolution_status": "needs_review",
                "agent_assessment": agent_assessment or {"status": "not_configured"},
                "resolution_method": None,
                "application_id": None,
                "identity_key": None,
                "canonical_application": None,
                "identity_evidence": (
                    [
                        {
                            "evidence_id": "user-submitted-url",
                            "evidence_type": "user_supplied_input",
                            "source_url": snapshot["submitted_url"] or "",
                            "source_title": "User-supplied application URL",
                            "source_authority": "unknown",
                            "verification_status": "not_verified",
                            "supports": "candidate_discovery_only",
                            "observed_value": (
                                urlsplit(snapshot["submitted_url"]).hostname
                                if snapshot["submitted_url"] else snapshot["submitted_input"]
                            ),
                            "relationship": "user_submitted_candidate",
                            "retrieved_at": _timestamp(_utc_now()),
                            "content_hash": None,
                            "notes": (
                                "Reachability does not establish official ownership."
                                if fetch_observation and fetch_observation.get("reachable")
                                else "User input is a candidate only; independent official evidence is absent."
                            ),
                        }
                    ]
                    if snapshot["submitted_url"] else []
                ),
                "resolution_reason": resolution_reason,
                "review_id": str(review_id),
                "fetch_observation": persisted_fetch_observation,
                "identity_diagnostics": identity_diagnostics or {},
            }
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
            _append_event(
                connection,
                lease,
                _event(
                    lease=lease,
                    trace_id=trace_id,
                    event_type="stage.needs_review",
                    stage_run_id=stage_run_id,
                    parent_event_id=review_event_id,
                    payload={
                        "stage_name": STAGE_NAME,
                        "attempt_number": attempt_number,
                        "stage_status": "needs_review",
                        "review_reason": resolution_reason,
                        "description": description,
                        "required_action": "Resolve the application identity.",
                        "execution_can_continue": False,
                    },
                    idempotency_key=f"stage-needs-review:{stage_run_id}",
                ),
            )
            _append_event(
                connection,
                lease,
                _event(
                    lease=lease,
                    trace_id=trace_id,
                    event_type="investigation.needs_review",
                    payload={
                        "review_id": str(review_id),
                        "stage_name": STAGE_NAME,
                        "reason_code": resolution_reason,
                    },
                    idempotency_key=f"investigation-needs-review:{lease.run_id}:{review_id}",
                ),
            )
            return ResolutionExecution(
                status="needs_review",
                application_id=None,
                review_id=review_id,
                reason=resolution_reason,
            )

    @staticmethod
    def _refresh_missing_developer_url(
        connection: Any,
        candidate: dict[str, Any],
        identity: VerifiedApplicationIdentity | None,
    ) -> list[dict[str, Any]] | None:
        """Give a reused application a docs starting page it never had.

        Only fills an empty developer_url, only from a fresh identity on the
        same canonical domain, and only appends that identity's documentation
        evidence. Existing evidence and identity fields are never replaced.
        """
        if identity is None or not identity.developer_url or candidate.get("developer_url"):
            return None
        new_docs = [
            item for item in identity.evidence
            if isinstance(item, dict)
            and item.get("evidence_type") == "official_developer_documentation"
            and item.get("observed_value") == candidate.get("canonical_domain")
            and item.get("source_url") == identity.developer_url
        ]
        if not new_docs:
            return None
        try:
            new_docs = _validate_evidence_records(new_docs)
        except ValueError:
            return None
        metadata = dict(candidate["metadata"])
        evidence = list(metadata.get("identity_evidence", [])) + new_docs
        metadata["identity_evidence"] = evidence
        connection.execute(
            """
            UPDATE private.oauth_applications
            SET developer_url=%s, metadata=%s::jsonb, updated_at=clock_timestamp()
            WHERE id=%s AND developer_url IS NULL
            """,
            (identity.developer_url, json.dumps(metadata, ensure_ascii=False), candidate["id"]),
        )
        return evidence

    def _create_or_reuse_verified(
        self,
        connection: Any,
        identity: VerifiedApplicationIdentity,
    ) -> tuple[UUID | None, list[dict[str, Any]], str]:
        if not identity.canonical_name.strip():
            raise ValueError("Verified application canonical_name is required.")
        evidence = _validate_evidence_records(identity.evidence)
        decision = resolve_official_domain(
            _identity_evidence_from_metadata(evidence)
        )
        if decision.status != "resolved" or not decision.canonical_domain or not decision.identity_key:
            return None, evidence, decision.reason

        classification = classify_application_input(identity.website_url)
        if classification.kind != "url" or not classification.normalized_url:
            raise ValueError("Verified application website_url must be HTTPS.")
        website_host = urlsplit(classification.normalized_url).hostname
        if website_host != decision.canonical_domain:
            raise ValueError("Verified website URL host must match the verified canonical domain.")

        normalized_name = normalize_application_name(identity.canonical_name)
        metadata = {
            "identity_policy_version": IDENTITY_POLICY,
            "identity_evidence": evidence,
            "application_variants": list(identity.application_variants),
        }
        row = connection.execute(
            """
            INSERT INTO private.oauth_applications
                (canonical_name,normalized_name,identity_key,canonical_domain,
                 website_url,developer_url,composio_toolkit_slug,aliases,metadata)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb)
            ON CONFLICT (identity_key) DO NOTHING
            RETURNING id
            """,
            (
                identity.canonical_name.strip(),
                normalized_name,
                decision.identity_key,
                decision.canonical_domain,
                classification.normalized_url,
                identity.developer_url,
                identity.composio_toolkit_slug,
                json.dumps(list(identity.aliases), ensure_ascii=False),
                json.dumps(metadata, ensure_ascii=False),
            ),
        ).fetchone()
        if row is not None:
            return UUID(str(row[0])), evidence, "verified_new_application_created"

        existing = connection.execute(
            """
            SELECT id,canonical_name,canonical_domain,identity_key,aliases,metadata
            FROM private.oauth_applications
            WHERE identity_key=%s
            FOR UPDATE
            """,
            (decision.identity_key,),
        ).fetchone()
        if existing is None:
            raise ApplicationResolutionError("Canonical identity uniqueness conflict could not be reloaded.")
        existing_aliases = existing[4] if isinstance(existing[4], list) else []
        existing_metadata = _json_object(existing[5])
        existing_decision = resolve_official_domain(
            _identity_evidence_from_metadata(existing_metadata.get("identity_evidence"))
        )
        # Same verified domain and identity key is the same application,
        # whatever the user typed ("Huging Face", "hugging-face", ...).
        if (
            existing[2] == decision.canonical_domain
            and existing[3] == decision.identity_key
            and existing_metadata.get("identity_policy_version") == IDENTITY_POLICY
            and existing_decision.status == "resolved"
            and existing_decision.canonical_domain == decision.canonical_domain
        ):
            return UUID(str(existing[0])), evidence, "existing_application_reused_after_unique_conflict"
        return None, evidence, "conflicting_identity_evidence"

    @staticmethod
    def _identity_key_for_application(connection: Any, application_id: UUID) -> str:
        row = connection.execute(
            "SELECT identity_key FROM private.oauth_applications WHERE id=%s",
            (application_id,),
        ).fetchone()
        if row is None or not isinstance(row[0], str):
            raise ApplicationResolutionError("Resolved canonical application identity is missing.")
        return row[0]

    @staticmethod
    def _canonical_application(connection: Any, application_id: UUID) -> dict[str, Any]:
        row = connection.execute(
            """
            SELECT canonical_name,normalized_name,canonical_domain,website_url,
                   developer_url,composio_toolkit_slug,aliases,metadata
            FROM private.oauth_applications WHERE id=%s
            """,
            (application_id,),
        ).fetchone()
        if row is None:
            raise ApplicationResolutionError("Resolved canonical application record is missing.")
        metadata = _json_object(row[7])
        return {
            "canonical_name": row[0],
            "normalized_name": row[1],
            "canonical_domain": row[2],
            "website_url": row[3],
            "developer_url": row[4],
            "composio_toolkit_slug": row[5],
            "aliases": row[6] if isinstance(row[6], list) else [],
            "application_variants": metadata.get("application_variants", []),
        }
