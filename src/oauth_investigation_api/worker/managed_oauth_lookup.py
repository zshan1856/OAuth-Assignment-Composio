"""Composio managed OAuth directory lookup.

The stage uses Composio's authenticated v3.1 toolkit search/detail APIs. It
never treats a toolkit name alone as proof of application identity, and it
persists only a redacted, allowlisted summary of managed-auth configuration.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
import socket
import unicodedata
from typing import Any, Callable
from urllib.parse import quote, urlencode, urlsplit
from uuid import UUID, uuid4

import aiohttp

from .application_resolution import (
    IDENTITY_POLICY,
    _append_event,
    _identity_evidence_from_metadata,
    _timestamp,
    _validate_evidence_records,
)
from ..identity_resolution import resolve_official_domain
from .lease import WorkerLease, WorkerLeaseRepository
from .official_identity import strip_domain_suffix
from .safe_http import PinnedPublicResolver, WorkerFetchError

STAGE_NAME = "managed_oauth_lookup"
INPUT_CONTRACT = "managed_oauth_lookup.input.v1"
OUTPUT_CONTRACT = "managed_oauth_lookup.output.v1"
COMPOSIO_API_BASE = "https://backend.composio.dev/api/v3.1"
COMPOSIO_API_HOST = "backend.composio.dev"
MANAGED_OAUTH_DIRECTORY_URL = "https://docs.composio.dev/toolkits/managed-auth"
MAX_SEARCH_RESULTS = 100
MAX_RESPONSE_BYTES = 1 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 12.0
_SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,127}$")
_PRODUCER = {
    "producer_type": "deterministic_service",
    "producer_name": STAGE_NAME,
    "producer_version": "1.0",
}


class ManagedOAuthLookupError(RuntimeError):
    """Stable, non-sensitive Composio lookup failure."""

    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code
        super().__init__("The Composio managed OAuth lookup could not be completed.")


@dataclass(frozen=True)
class ManagedOAuthLookupExecution:
    status: str
    toolkit_slug: str | None
    reason: str


@dataclass(frozen=True)
class _ComposioResponse:
    status_code: int
    body: bytes
    content_type: str


@dataclass(frozen=True)
class _Source:
    url: str
    title: str
    content_hash: str
    excerpt: str
    retrieval_status: str = "retrieved"
    http_status: int = 200
    category: str = "managed_oauth_directory"
    discovery_method: str = "composio_managed_oauth_api"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _normalise_name(value: str) -> str | None:
    """Normalize names without discarding letters from non-Latin scripts.

    NFKC handles compatibility forms before case-folding. Unicode letters and
    numbers are retained; punctuation and whitespace become token separators.
    A value containing no letters or numbers is not a usable identity signal.
    """
    normalized = unicodedata.normalize("NFKC", value).casefold()
    tokens: list[str] = []
    current: list[str] = []
    has_alphanumeric = False
    for character in normalized:
        category = unicodedata.category(character)
        if category.startswith(("L", "N", "M")):
            current.append(character)
            if category.startswith(("L", "N")):
                has_alphanumeric = True
        else:
            if current:
                tokens.append("".join(current))
                current = []
    if current:
        tokens.append("".join(current))
    return " ".join(tokens) if has_alphanumeric else None


def _normalise_host(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = urlsplit(value.strip() if "://" in value else f"https://{value.strip()}")
        if parsed.scheme != "https" or not parsed.hostname or parsed.port not in (None, 443):
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        return parsed.hostname.encode("idna").decode("ascii").lower().rstrip(".")
    except (UnicodeError, ValueError):
        return None


def _safe_json_object(body: bytes) -> dict[str, Any]:
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ManagedOAuthLookupError("malformed_json_response") from None
    if not isinstance(value, dict):
        raise ManagedOAuthLookupError("malformed_json_response")
    return value


def _managed_schemes(value: Any) -> list[str] | None:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        return None
    return sorted({item.strip().lower() for item in value if item.strip()})


def _managed_config_summaries(value: Any) -> list[dict[str, Any]]:
    """Return only public, non-secret managed app identifiers/scopes."""
    if not isinstance(value, list):
        return []
    summaries: list[dict[str, Any]] = []
    for item in value[:20]:
        if not isinstance(item, dict):
            continue
        summary: dict[str, Any] = {}
        managed_app_id = item.get("managed_app_id")
        if isinstance(managed_app_id, str) and managed_app_id:
            summary["managed_app_id"] = managed_app_id[:128]
        if isinstance(item.get("is_default"), bool):
            summary["is_default"] = item["is_default"]
        mode = item.get("mode")
        if isinstance(mode, str):
            summary["mode"] = mode[:40]
        for key in ("scopes", "user_scopes"):
            scope_object = item.get(key)
            available = scope_object.get("available") if isinstance(scope_object, dict) else None
            if isinstance(available, list):
                summary[key] = {
                    "available": [
                        scope[:300] for scope in available[:200]
                        if isinstance(scope, str) and scope.strip()
                    ]
                }
        summaries.append(summary)
    return summaries


def _candidate_identity(item: dict[str, Any], canonical_name: str, canonical_domain: str) -> str:
    name = item.get("name")
    meta = item.get("meta")
    app_url = meta.get("app_url") if isinstance(meta, dict) else None
    candidate_host = _normalise_host(app_url)
    canonical_normalized = _normalise_name(canonical_name)
    candidate_normalized = _normalise_name(name) if isinstance(name, str) else None
    if canonical_normalized is None:
        return "identity_unverifiable"
    name_match = candidate_normalized is not None and candidate_normalized == canonical_normalized
    domain_match = candidate_host == canonical_domain
    if name_match and domain_match:
        return "exact_name_and_domain"
    if domain_match:
        return "exact_domain"
    if name_match:
        return "name_only"
    if candidate_normalized is None and candidate_host is None:
        return "identity_unverifiable"
    return "no_match"


def _select_candidate(
    items: list[Any], canonical_name: str, canonical_domain: str, *, truncated: bool
) -> tuple[str, dict[str, Any] | None, str]:
    matches: list[tuple[str, dict[str, Any]]] = []
    identity_unverifiable = False
    for item in items:
        if not isinstance(item, dict):
            identity_unverifiable = True
            continue
        match = _candidate_identity(item, canonical_name, canonical_domain)
        if match == "identity_unverifiable":
            identity_unverifiable = True
        elif match != "no_match":
            matches.append((match, item))

    exact_identity = [
        item for method, item in matches if method == "exact_name_and_domain"
    ]
    domain_only = [item for method, item in matches if method == "exact_domain"]
    name_only = [item for method, item in matches if method == "name_only"]
    if len(exact_identity) == 1 and not truncated and not domain_only and not name_only:
        return "matched", exact_identity[0], "exact_name_and_domain"
    if exact_identity or domain_only or name_only or truncated or identity_unverifiable:
        if identity_unverifiable:
            reason = "candidate_identity_unverifiable"
        elif exact_identity and len(exact_identity) > 1:
            reason = "multiple_exact_identity_matches"
        elif domain_only:
            reason = "domain_match_without_exact_name_match"
        elif name_only:
            reason = "name_match_without_verified_domain_match"
        else:
            reason = "search_results_truncated"
        return "ambiguous", None, reason
    return "unsupported", None, "no_identity_matched_toolkit"


async def _fetch_composio_json(url: str, *, api_key: str) -> _ComposioResponse:
    """Fetch only fixed-host Composio API URLs with pinned public DNS and no redirects."""
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != COMPOSIO_API_HOST
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.path.startswith("/api/v3.1/toolkits")
    ):
        raise ManagedOAuthLookupError("composio_destination_rejected")
    if not isinstance(api_key, str) or not api_key.strip() or len(api_key) > 4096:
        raise ManagedOAuthLookupError("api_key_missing")

    resolver = PinnedPublicResolver()
    connector = aiohttp.TCPConnector(
        resolver=resolver,
        use_dns_cache=False,
        force_close=True,
        ssl=True,
        family=socket.AF_UNSPEC,
        limit=1,
        limit_per_host=1,
    )
    timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)
    try:
        async with aiohttp.ClientSession(
            connector=connector,
            timeout=timeout,
            trust_env=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            auto_decompress=False,
            headers={
                "x-api-key": api_key.strip(),
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
        ) as session:
            async with session.get(url, allow_redirects=False) as response:
                if 300 <= response.status < 400:
                    raise ManagedOAuthLookupError("unexpected_redirect")
                if response.status != 200:
                    reason = (
                        "authentication_failed" if response.status in (401, 403)
                        else "rate_limited" if response.status == 429
                        else "upstream_error" if response.status >= 500
                        else "http_error"
                    )
                    raise ManagedOAuthLookupError(reason)
                content_type = response.headers.get("content-type", "")
                if "application/json" not in content_type.lower():
                    raise ManagedOAuthLookupError("unexpected_content_type")
                content_length = response.headers.get("content-length")
                if content_length:
                    try:
                        if int(content_length) > MAX_RESPONSE_BYTES:
                            raise ManagedOAuthLookupError("response_too_large")
                    except ValueError:
                        raise ManagedOAuthLookupError("malformed_response") from None
                body = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise ManagedOAuthLookupError("response_too_large")
                    body.extend(chunk)
                return _ComposioResponse(response.status, bytes(body), content_type)
    except ManagedOAuthLookupError:
        raise
    except (aiohttp.ClientError, OSError, TimeoutError, WorkerFetchError):
        raise ManagedOAuthLookupError("network_unavailable") from None
    finally:
        if not connector.closed:
            await connector.close()
        await resolver.close()


class ComposioManagedOAuthClient:
    """Small authenticated client for Composio's toolkit search and detail APIs."""

    def __init__(
        self,
        api_key: str | None,
        *,
        fetcher: Callable[..., Any] = _fetch_composio_json,
    ) -> None:
        self.api_key = api_key.strip() if isinstance(api_key, str) and api_key.strip() else None
        self.fetcher = fetcher

    async def lookup(self, canonical_name: str, canonical_domain: str) -> dict[str, Any]:
        if not self.api_key:
            raise ManagedOAuthLookupError("api_key_missing")
        # Older app rows can hold the site's domain as their name
        # ("Calendly.com"); Composio lists the brand ("Calendly").
        canonical_name = strip_domain_suffix(canonical_name, canonical_domain)
        search_url = (
            f"{COMPOSIO_API_BASE}/toolkits?"
            + urlencode({"search": canonical_name, "limit": MAX_SEARCH_RESULTS})
        )
        search_response = await self.fetcher(search_url, api_key=self.api_key)
        search_body = _safe_json_object(search_response.body)
        items = search_body.get("items")
        if not isinstance(items, list):
            raise ManagedOAuthLookupError("malformed_toolkit_search")
        truncated = bool(search_body.get("next_cursor"))
        selection, candidate, match_method = _select_candidate(
            items, canonical_name, canonical_domain, truncated=truncated
        )
        search_source = _Source(
            url=search_url,
            title="Composio toolkit directory search",
            content_hash=sha256(search_response.body).hexdigest(),
            excerpt=json.dumps(
                {
                    "result_count": len(items),
                    "next_page_available": truncated,
                    "matched_candidate_slugs": [
                        item.get("slug") for item in items
                        if isinstance(item, dict)
                        and _candidate_identity(item, canonical_name, canonical_domain) != "no_match"
                        and isinstance(item.get("slug"), str)
                    ][:20],
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        )
        if selection != "matched" or candidate is None:
            return {
                "lookup_status": selection,
                "match_method": match_method,
                "toolkit": None,
                "managed_auth": [],
                "provider_side_oauth_setup_required": None,
                "limitations": [] if selection == "unsupported" else [match_method],
                "sources": [search_source],
            }

        slug = candidate.get("slug")
        if not isinstance(slug, str) or not _SLUG_PATTERN.fullmatch(slug):
            raise ManagedOAuthLookupError("malformed_toolkit_slug")
        detail_url = f"{COMPOSIO_API_BASE}/toolkits/{quote(slug, safe='')}"
        detail_response = await self.fetcher(detail_url, api_key=self.api_key)
        detail = _safe_json_object(detail_response.body)
        if detail.get("slug") != slug:
            raise ManagedOAuthLookupError("toolkit_detail_identity_mismatch")
        detail_name = detail.get("name")
        if (
            not isinstance(detail_name, str)
            or _normalise_name(detail_name) != _normalise_name(canonical_name)
        ):
            raise ManagedOAuthLookupError("toolkit_detail_name_mismatch")
        meta = detail.get("meta")
        app_url = meta.get("app_url") if isinstance(meta, dict) else None
        if _normalise_host(app_url) != canonical_domain:
            raise ManagedOAuthLookupError("toolkit_detail_domain_mismatch")
        schemes = _managed_schemes(detail.get("composio_managed_auth_schemes"))
        if schemes is None:
            raise ManagedOAuthLookupError("malformed_managed_auth_schemes")
        configs = _managed_config_summaries(detail.get("composio_managed_auth"))
        oauth_supported = "oauth2" in schemes
        detail_excerpt = {
            "slug": slug,
            "name": detail_name if isinstance(detail_name, str) else candidate.get("name"),
            "app_url": app_url,
            "composio_managed_auth_schemes": schemes,
            "composio_managed_auth": configs,
        }
        detail_source = _Source(
            url=detail_url,
            title=f"Composio toolkit details: {slug}",
            content_hash=sha256(detail_response.body).hexdigest(),
            excerpt=json.dumps(detail_excerpt, ensure_ascii=False, separators=(",", ":"))[:4000],
            category="managed_oauth_toolkit",
        )
        return {
            "lookup_status": "supported" if oauth_supported else "unsupported",
            "match_method": match_method,
            "toolkit": {
                "slug": slug,
                "name": detail_excerpt["name"],
                "app_url": app_url,
                "managed_auth_schemes": schemes,
            },
            "managed_auth": configs,
            "provider_side_oauth_setup_required": not oauth_supported,
            "limitations": [] if oauth_supported else ["matched_toolkit_has_no_managed_oauth2_scheme"],
            "sources": [search_source, detail_source],
        }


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
        "producer": dict(_PRODUCER),
        "payload": payload,
        "artifact_refs": [],
        "error": None,
        "metadata": {"idempotency_key": idempotency_key},
    }


class ComposioManagedOAuthLookupStage:
    """Look up managed OAuth support for the verified application in one run."""

    def __init__(
        self,
        repository: WorkerLeaseRepository,
        *,
        api_key: str | None,
        client: ComposioManagedOAuthClient | None = None,
    ) -> None:
        self.repository = repository
        self.client = client or ComposioManagedOAuthClient(api_key)

    async def __call__(self, lease: WorkerLease) -> ManagedOAuthLookupExecution:
        return await self.execute(lease)

    async def execute(self, lease: WorkerLease) -> ManagedOAuthLookupExecution:
        if not isinstance(lease, WorkerLease):
            raise TypeError("A valid in-memory worker lease is required.")
        snapshot, stage_run_id, attempt_number, started_at, started_event_id, existing = (
            await asyncio.to_thread(self._begin_stage, lease)
        )
        if existing is not None:
            return ManagedOAuthLookupExecution(
                status=existing.get("lookup_status", "unavailable"),
                toolkit_slug=(existing.get("toolkit") or {}).get("slug"),
                reason="already_completed",
            )

        try:
            result = await self.client.lookup(
                snapshot["canonical_name"], snapshot["canonical_domain"]
            )
        except ManagedOAuthLookupError as exc:
            result = {
                "lookup_status": "unavailable",
                "match_method": None,
                "toolkit": None,
                "managed_auth": [],
                "provider_side_oauth_setup_required": None,
                "limitations": [exc.reason_code],
                "sources": [],
            }
        except (ValueError, OSError, asyncio.TimeoutError):
            result = {
                "lookup_status": "unavailable",
                "match_method": None,
                "toolkit": None,
                "managed_auth": [],
                "provider_side_oauth_setup_required": None,
                "limitations": ["lookup_unavailable"],
                "sources": [],
            }

        output = {
            "contract_version": OUTPUT_CONTRACT,
            **{
                key: value for key, value in result.items()
                if key != "sources"
            },
            "application": {
                "application_id": str(snapshot["application_id"]),
                "canonical_name": snapshot["canonical_name"],
                "canonical_domain": snapshot["canonical_domain"],
            },
            "directory": {
                "name": "Composio managed OAuth apps",
                "documentation_url": MANAGED_OAUTH_DIRECTORY_URL,
                "api_version": "v3.1",
            },
            "sources": [
                {
                    "source_id": None,
                    "url": source.url,
                    "title": source.title,
                    "authority": "official",
                    "retrieval_status": source.retrieval_status,
                    "http_status": source.http_status,
                    "content_hash": source.content_hash,
                    "category": source.category,
                }
                for source in result.get("sources", [])
            ],
        }
        await asyncio.to_thread(
            self._persist_result,
            lease,
            snapshot,
            stage_run_id,
            attempt_number,
            started_at,
            started_event_id,
            result.get("sources", []),
            output,
        )
        toolkit = result.get("toolkit") or {}
        return ManagedOAuthLookupExecution(
            status=result["lookup_status"],
            toolkit_slug=toolkit.get("slug"),
            reason=(result.get("limitations") or [result["lookup_status"]])[0],
        )

    def _begin_stage(
        self, lease: WorkerLease
    ) -> tuple[dict[str, Any], UUID, int, datetime, UUID, dict[str, Any] | None]:
        with self.repository.fenced_transaction(lease) as connection:
            row = connection.execute(
                """
                SELECT r.investigation_id,r.execution_mode,i.application_id,
                       a.canonical_name,a.canonical_domain,a.metadata
                FROM private.oauth_investigation_runs r
                JOIN private.oauth_investigations i ON i.id=r.investigation_id
                LEFT JOIN private.oauth_applications a ON a.id=i.application_id
                WHERE r.id=%s
                FOR UPDATE OF r,i
                """,
                (lease.run_id,),
            ).fetchone()
            if row is None:
                raise ManagedOAuthLookupError("investigation_run_not_found")
            investigation_id, execution_mode, application_id, canonical_name, canonical_domain, app_metadata = row
            if application_id is None or not canonical_name or not canonical_domain:
                raise ManagedOAuthLookupError("application_resolution_incomplete")
            if not isinstance(app_metadata, dict):
                try:
                    app_metadata = json.loads(app_metadata) if isinstance(app_metadata, str) else {}
                except json.JSONDecodeError:
                    app_metadata = {}
            evidence_records = app_metadata.get("identity_evidence")
            if (
                app_metadata.get("identity_policy_version") != IDENTITY_POLICY
                or not isinstance(evidence_records, list)
                or not evidence_records
            ):
                raise ManagedOAuthLookupError("verified_application_identity_missing")
            try:
                validated_records = _validate_evidence_records(evidence_records)
                identity_decision = resolve_official_domain(
                    _identity_evidence_from_metadata(validated_records)
                )
            except (TypeError, ValueError):
                raise ManagedOAuthLookupError("verified_application_identity_invalid") from None
            if (
                identity_decision.status != "resolved"
                or identity_decision.canonical_domain != canonical_domain
                or identity_decision.identity_key != f"domain:v1:{canonical_domain}"
            ):
                raise ManagedOAuthLookupError("verified_application_identity_mismatch")
            trace = connection.execute(
                """
                SELECT trace_id FROM private.oauth_investigation_events
                WHERE run_id=%s ORDER BY sequence_number LIMIT 1
                """,
                (lease.run_id,),
            ).fetchone()
            if trace is None:
                raise ManagedOAuthLookupError("investigation_trace_missing")
            trace_id = UUID(str(trace[0]))
            existing = connection.execute(
                """
                SELECT id,attempt_number,started_at,output_json
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name=%s
                ORDER BY attempt_number DESC LIMIT 1 FOR UPDATE
                """,
                (lease.run_id, STAGE_NAME),
            ).fetchone()
            if existing and existing[3] is not None:
                return (
                    {
                        "application_id": UUID(str(application_id)),
                        "canonical_name": canonical_name,
                        "canonical_domain": canonical_domain,
                        "investigation_id": UUID(str(investigation_id)),
                        "execution_mode": execution_mode,
                        "trace_id": trace_id,
                    },
                    UUID(str(existing[0])),
                    int(existing[1]),
                    existing[2],
                    UUID(int=0),
                    self._json_object(existing[3]),
                )
            if existing and existing[2] is not None:
                stage_run_id = UUID(str(existing[0]))
                attempt_number = int(existing[1])
                started_at = existing[2]
                started = connection.execute(
                    """
                    SELECT event_id FROM private.oauth_investigation_events
                    WHERE run_id=%s AND stage_run_id=%s AND event_type='stage.started'
                    ORDER BY sequence_number LIMIT 1
                    """,
                    (lease.run_id, stage_run_id),
                ).fetchone()
                if started is None:
                    raise ManagedOAuthLookupError("active_stage_start_event_missing")
                started_event_id = UUID(str(started[0]))
            else:
                attempt_number = 1 if existing is None else int(existing[1]) + 1
                started_at = _utc_now()
                stage_input = {
                    "contract_version": INPUT_CONTRACT,
                    "application_id": str(application_id),
                    "canonical_name": canonical_name,
                    "canonical_domain": canonical_domain,
                    "directory_url": MANAGED_OAUTH_DIRECTORY_URL,
                    "api_version": "v3.1",
                    "search_limit": MAX_SEARCH_RESULTS,
                }
                inserted = connection.execute(
                    """
                    INSERT INTO private.oauth_investigation_stage_runs
                        (run_id,stage_name,attempt_number,input_json,updated_at)
                    VALUES (%s,%s,%s,%s::jsonb,clock_timestamp()) RETURNING id
                    """,
                    (
                        lease.run_id,
                        STAGE_NAME,
                        attempt_number,
                        json.dumps(stage_input, ensure_ascii=False, separators=(",", ":")),
                    ),
                ).fetchone()
                if inserted is None:
                    raise ManagedOAuthLookupError("stage_row_creation_failed")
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
                            "initial" if execution_mode == "initial"
                            else "resume" if execution_mode == "resume" else "retry"
                        ),
                        "started_at": _timestamp(started_at),
                    },
                    idempotency_key=f"stage-started:{stage_run_id}",
                    timestamp=started_at,
                )
                started_event_id, _, replayed = _append_event(connection, lease, start_event)
                if replayed:
                    raise ManagedOAuthLookupError("stage_start_event_replayed")
            snapshot = {
                "application_id": UUID(str(application_id)),
                "canonical_name": canonical_name,
                "canonical_domain": canonical_domain,
                "investigation_id": UUID(str(investigation_id)),
                "execution_mode": execution_mode,
                "trace_id": trace_id,
            }
            return snapshot, stage_run_id, attempt_number, started_at, started_event_id, None

    @staticmethod
    def _json_object(value: Any) -> dict[str, Any]:
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                value = None
        if not isinstance(value, dict):
            raise ManagedOAuthLookupError("persisted_stage_output_invalid")
        return value

    def _persist_result(
        self,
        lease: WorkerLease,
        snapshot: dict[str, Any],
        stage_run_id: UUID,
        attempt_number: int,
        started_at: datetime,
        started_event_id: UUID,
        sources: list[_Source],
        output: dict[str, Any],
    ) -> None:
        with self.repository.fenced_transaction(lease) as connection:
            stage = connection.execute(
                """
                SELECT id FROM private.oauth_investigation_stage_runs
                WHERE id=%s AND run_id=%s AND stage_name=%s FOR UPDATE
                """,
                (stage_run_id, lease.run_id, STAGE_NAME),
            ).fetchone()
            if stage is None:
                raise ManagedOAuthLookupError("stage_row_missing_before_persistence")
            source_ids: dict[str, str] = {}
            for source in sources:
                metadata = {
                    "contract_version": OUTPUT_CONTRACT,
                    "discovery_method": source.discovery_method,
                    "document_category": source.category,
                    "relevance": "high",
                    "content_type": "application/json",
                    "extraction_status": "completed",
                }
                inserted = connection.execute(
                    """
                    INSERT INTO private.oauth_guide_sources
                        (investigation_id,run_id,stage_run_id,source_url,canonical_url,
                         title,source_authority,retrieval_status,http_status,retrieved_at,
                         content_hash,content_excerpt,metadata)
                    VALUES (%s,%s,%s,%s,%s,%s,'official',%s,%s,%s,%s,%s,%s::jsonb)
                    RETURNING id
                    """,
                    (
                        snapshot["investigation_id"],
                        lease.run_id,
                        stage_run_id,
                        source.url,
                        MANAGED_OAUTH_DIRECTORY_URL,
                        source.title,
                        source.retrieval_status,
                        source.http_status,
                        _utc_now(),
                        source.content_hash,
                        source.excerpt[:4000],
                        json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
                    ),
                ).fetchone()
                if inserted is None:
                    raise ManagedOAuthLookupError("source_row_creation_failed")
                source_id = str(inserted[0])
                source_ids[source.url] = source_id
                _append_event(
                    connection,
                    lease,
                    _stage_event(
                        lease=lease,
                        trace_id=snapshot["trace_id"],
                        event_type="source.discovered",
                        stage_run_id=stage_run_id,
                        parent_event_id=started_event_id,
                        payload={
                            "source_key": source_id,
                            "url": source.url,
                            "authority": "official",
                            "relevance": "high",
                        },
                        idempotency_key=f"managed-oauth-source-discovered:{source_id}",
                    ),
                )
                _append_event(
                    connection,
                    lease,
                    _stage_event(
                        lease=lease,
                        trace_id=snapshot["trace_id"],
                        event_type="source.retrieved",
                        stage_run_id=stage_run_id,
                        parent_event_id=started_event_id,
                        payload={
                            "source_key": source_id,
                            "url": source.url,
                            "retrieval_status": source.retrieval_status,
                            "http_status": source.http_status or 0,
                            "content_type": "application/json",
                        },
                        idempotency_key=f"managed-oauth-source-retrieved:{source_id}",
                    ),
                )
            for item in output.get("sources", []):
                if isinstance(item, dict):
                    item["source_id"] = source_ids.get(item.get("url"))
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
            completed_at = _utc_now()
            _append_event(
                connection,
                lease,
                _stage_event(
                    lease=lease,
                    trace_id=snapshot["trace_id"],
                    event_type="stage.completed",
                    stage_run_id=stage_run_id,
                    parent_event_id=started_event_id,
                    payload={
                        "stage_name": STAGE_NAME,
                        "attempt_number": attempt_number,
                        "stage_status": "completed",
                        "started_at": _timestamp(started_at),
                        "completed_at": _timestamp(completed_at),
                        "duration_ms": max(0, int((completed_at - started_at).total_seconds() * 1000)),
                    },
                    idempotency_key=f"stage-completed:{stage_run_id}",
                    timestamp=completed_at,
                ),
            )
