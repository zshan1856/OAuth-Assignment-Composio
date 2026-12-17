"""Bounded discovery of official OAuth and provider setup documentation.

The stage starts only from an application resolved by Application Resolution.
It follows a small set of relevant links on that verified developer-documentation
host, uses the existing pinned HTTPS transport, and persists source records and
events under the active worker lease. It is not a general-purpose crawler.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from html.parser import HTMLParser
import json
import re
from typing import Any
from urllib.parse import urldefrag, urljoin, urlsplit
from uuid import UUID, uuid4

from ..api1_input_classification import classify_application_input
from .application_resolution import _append_event, _timestamp
from .lease import WorkerLease, WorkerLeaseRepository
from .safe_http import SourceFetchBudget, WorkerFetchError, fetch_https_url
from .specialized_agent_contracts import (
    build_agent_failure_assessment,
    validate_agent_envelope,
    validate_documentation_assessment,
)

STAGE_NAME = "documentation_discovery"
INPUT_CONTRACT = "documentation_discovery.input.v1"
OUTPUT_CONTRACT = "documentation_discovery.output.v1"
MAX_DISCOVERED_LINKS = 24
MAX_PARSED_ANCHORS = 2000
MAX_SOURCE_PAGES = 8
MAX_RESEARCH_PAGES = 8  # extra pages found by targeted official-docs searches
MAX_GAP_PAGES = 4  # extra pages fetched for the agent's research questions
MAX_GAP_QUESTIONS = 2
MAX_TOTAL_SOURCES = MAX_SOURCE_PAGES + MAX_RESEARCH_PAGES + MAX_GAP_PAGES + 2 + 1 + 4
THIN_PAGE_CHARS = 600  # visible text below this is treated as an empty shell page
DOCS_SUBDOMAIN_PREFIXES = ("docs", "developer", "developers")
MAX_SUBDOMAIN_LINKS = 4
LLMS_TXT_KEYWORDS = re.compile(r"oauth|authenticat|authoriz|scope|token|app-?(?:review|registration|listing)", re.IGNORECASE)
MAX_EXCERPT_CHARS = 12000
MAX_AGENT_EXCERPT_CHARS = 2500
RESEARCH_FETCH_BUDGET_SECONDS = 150.0
# Fixed coverage checklist for targeted searches. Each intent is sent as a
# search focus together with the application name; results are untrusted
# candidates and only official-host pages are fetched.
RESEARCH_INTENTS = (
    "how to create or register an OAuth app or API client in the developer settings or console",
    "OAuth 2.0 authorization code flow: authorize and token endpoints, PKCE, refresh tokens and token expiry",
    "OAuth scopes or permissions reference for third-party apps",
    "app review, verification, approval or publishing requirements before other users can authorize an OAuth app",
)
WELL_KNOWN_PATHS = (
    "/.well-known/openid-configuration",
    "/.well-known/oauth-authorization-server",
    # Some providers (for example LinkedIn) publish it under /oauth.
    "/oauth/.well-known/openid-configuration",
)
MAX_PARSED_BYTES = 2 * 1024 * 1024
PRODUCER = {
    "producer_type": "deterministic_service",
    "producer_name": STAGE_NAME,
    "producer_version": "1.0",
}

_CATEGORY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("oauth_setup", re.compile(r"oauth|authori[sz]ation|access[-_ ]?token|refresh[-_ ]?token|callback", re.I)),
    ("application_registration", re.compile(r"register(?:ing)? (?:an? )?app|create (?:an? )?app|app registration|developer console|client registration", re.I)),
    ("provider_configuration", re.compile(r"configuration|config(?:ure)?|redirect uri|redirect url|scopes?|permissions?|client id|client secret|credentials", re.I)),
    ("approval_and_verification", re.compile(r"approval|verification|verify(?:ing)? (?:your )?app|app review|production access|restricted access", re.I)),
    ("api_reference", re.compile(r"api reference|api documentation|endpoints?|webhooks?|sdk reference", re.I)),
    ("developer_overview", re.compile(r"developer|getting started|quick ?start|platform docs|documentation", re.I)),
)
_CATEGORY_PRIORITY = {
    "oauth_setup": 0,
    "application_registration": 1,
    "provider_configuration": 2,
    "approval_and_verification": 3,
    "api_reference": 4,
    "developer_overview": 5,
}
_COVERAGE_CATEGORIES = tuple(_CATEGORY_PRIORITY)


class DocumentationDiscoveryError(RuntimeError):
    """A stable, non-sensitive Documentation Discovery failure."""


@dataclass(frozen=True)
class DocumentationDiscoveryExecution:
    # "status" is the pipeline execution status consumed by the orchestrator.
    # "discovery_status" separately describes source coverage/retrieval quality.
    status: str
    source_count: int
    reason: str
    discovery_status: str = "completed"


@dataclass(frozen=True)
class _Link:
    url: str
    label: str
    category: str
    relevance: str


@dataclass(frozen=True)
class _Page:
    title: str
    canonical_url: str | None
    body_text: str
    body_truncated: bool
    links: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class _RetrievedSource:
    source_id: UUID
    url: str
    title: str
    category: str
    relevance: str
    retrieval_status: str
    http_status: int | None
    content_type: str | None
    canonical_url: str | None
    retrieved_at: str | None
    content_hash: str | None
    excerpt: str | None
    discovery_method: str
    final_url: str | None = None
    page: _Page | None = None


class _DocumentationParser(HTMLParser):
    """Extract only bounded visible text, canonical URL and anchor labels."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.body_parts: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.canonical_url: str | None = None
        self._in_title = False
        self._in_anchor = False
        self._anchor_href = ""
        self._anchor_text: list[str] = []
        self._skip_content = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        values = {key.lower(): value or "" for key, value in attrs}
        if tag == "title":
            self._in_title = True
        elif tag == "link":
            rel = {part.lower() for part in values.get("rel", "").split()}
            if "canonical" in rel and values.get("href"):
                self.canonical_url = values["href"].strip()
        elif tag in {"script", "style", "noscript", "svg"}:
            self._skip_content += 1
        elif tag == "a" and values.get("href"):
            self._in_anchor = True
            self._anchor_href = values["href"].strip()
            self._anchor_text = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
        elif tag in {"script", "style", "noscript", "svg"} and self._skip_content:
            self._skip_content -= 1
        elif tag == "a" and self._in_anchor:
            label = " ".join(" ".join(self._anchor_text).split())[:300]
            if len(self.links) < MAX_PARSED_ANCHORS:
                self.links.append((self._anchor_href, label))
            self._in_anchor = False
            self._anchor_href = ""
            self._anchor_text = []

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        if not self._skip_content:
            self.body_parts.append(data)
        if self._in_anchor:
            self._anchor_text.append(data)

    def result(self) -> _Page:
        full_text = " ".join(" ".join(self.body_parts).split())
        return _Page(
            title=" ".join(" ".join(self.title_parts).split())[:300],
            canonical_url=self.canonical_url,
            body_text=_select_bounded_excerpt(full_text),
            body_truncated=len(full_text) > MAX_EXCERPT_CHARS,
            # Bound parser memory while filtering relevance before the 24-link
            # selection limit, so navigation links do not crowd out OAuth links.
            links=tuple(self.links[:MAX_PARSED_ANCHORS]),
        )




def _select_bounded_excerpt(body_text: str) -> str:
    """Select a bounded excerpt that samples relevant requirements across a page.

    The source record still stores at most MAX_EXCERPT_CHARS. When the page is
    longer, OAuth/configuration/registration/approval sentences are preferred
    over an unconditional prefix-only slice. Selected sentences retain source
    order so quotations remain traceable to the original page text.
    """
    normalized = " ".join(body_text.split())
    if len(normalized) <= MAX_EXCERPT_CHARS:
        return normalized

    # Split only where sentence punctuation is followed by whitespace, so
    # domains (GitHub.com), versions and abbreviations stay intact and quotes
    # taken from the excerpt remain complete sentences.
    segments = [
        segment.strip()
        for segment in re.split(r"(?<=[.!?])\s+", normalized)
        if segment.strip()
    ]
    if not segments:
        return normalized[:MAX_EXCERPT_CHARS]

    category_weights = {
        "oauth_setup": 6,
        "provider_configuration": 6,
        "application_registration": 5,
        "approval_and_verification": 4,
        "api_reference": 2,
        "developer_overview": 1,
    }
    scored: list[tuple[int, int, str]] = []
    for index, segment in enumerate(segments):
        score = sum(
            weight for category, pattern in _CATEGORY_RULES
            if pattern.search(segment)
            for weight in [category_weights[category]]
        )
        if re.search(
            r"\b(?:must|required|shall|only|cannot|should not|is required)\b",
            segment,
            re.IGNORECASE,
        ):
            score += 2
        scored.append((score, index, segment))

    relevant = [item for item in scored if item[0] > 0]
    if not relevant:
        return normalized[:MAX_EXCERPT_CHARS]

    selected: dict[int, str] = {}
    used = 0
    # Rank by relevance, then original order for deterministic tie-breaking.
    for _score, index, segment in sorted(relevant, key=lambda item: (-item[0], item[1])):
        cost = len(segment) + (1 if selected else 0)
        if used + cost <= MAX_EXCERPT_CHARS:
            selected[index] = segment
            used += cost

    # Fill remaining capacity with the earliest context sentences.
    for index, segment in enumerate(segments):
        if index in selected:
            continue
        cost = len(segment) + (1 if selected else 0)
        if used + cost <= MAX_EXCERPT_CHARS:
            selected[index] = segment
            used += cost

    if not selected:
        return normalized[:MAX_EXCERPT_CHARS]
    return " ".join(selected[index] for index in sorted(selected))


def _parse_documentation(body: bytes) -> _Page | None:
    if not isinstance(body, bytes) or not body:
        return None
    try:
        parser = _DocumentationParser()
        parser.feed(body[:MAX_PARSED_BYTES].decode("utf-8", errors="replace"))
        parser.close()
        return parser.result()
    except (ValueError, AssertionError):
        return None


def _category_for(value: str) -> str | None:
    for category, pattern in _CATEGORY_RULES:
        if pattern.search(value):
            return category
    return None


def _normalise_candidate_url(href: str, base_url: str, trusted_host: str) -> str | None:
    if not isinstance(href, str) or not href.strip():
        return None
    try:
        joined, _fragment = urldefrag(urljoin(base_url, href.strip()))
        classified = classify_application_input(joined)
        if classified.kind != "url" or not classified.normalized_url:
            return None
        parsed = urlsplit(classified.normalized_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.hostname.lower().rstrip(".") != trusted_host
        ):
            return None
        return classified.normalized_url
    except (TypeError, ValueError):
        return None


def _discover_links(page: _Page, base_url: str, trusted_host: str) -> list[_Link]:
    candidates: dict[str, _Link] = {}
    for href, label in page.links:
        url = _normalise_candidate_url(href, base_url, trusted_host)
        if url is None or _is_unhelpful_url(url):
            continue
        category = _category_for(f"{href} {label}")
        if category is None:
            continue
        relevance = "high" if category in {
            "oauth_setup", "application_registration", "provider_configuration",
            "approval_and_verification",
        } else "medium"
        candidate = _Link(url, label or url, category, relevance)
        current = candidates.get(url)
        if current is None or _CATEGORY_PRIORITY[category] < _CATEGORY_PRIORITY[current.category]:
            candidates[url] = candidate
    return sorted(
        candidates.values(),
        key=lambda item: (_CATEGORY_PRIORITY[item.category], item.url),
    )[:MAX_DISCOVERED_LINKS]


_UNHELPFUL_URL = re.compile(
    r"%7b|\{|/api/article/body|/changelog|/release-notes|/blog/|/community|/forum|"
    r"/discussions?/|/audit-?logs?|/status\b|/careers|/pricing\b|/legal/|/privacy\b",
    re.IGNORECASE,
)
_OAUTH_ENDPOINT_PATH = re.compile(r"/(?:oauth2?|login/oauth)/(?:authorize|token|device)\b", re.IGNORECASE)
_RESEARCH_SIGNALS: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"creat|regist|new[-_ ]app|set ?up|setting[-_ ]up", re.I), 6),
    (re.compile(r"oauth|authori[sz]", re.I), 5),
    (re.compile(r"scope|permission", re.I), 4),
    (re.compile(r"review|verif|approv|publish|marketplace|distribut|go[-_ ]live|production", re.I), 4),
    (re.compile(r"token|refresh|pkce|redirect|callback", re.I), 3),
    (re.compile(r"quick ?start|getting[-_ ]started|overview", re.I), 2),
    # MCP-server and AI-tool pages describe connecting an AI client to the
    # provider, not registering an OAuth app for your own product.
    (re.compile(r"\bmcp\b|/mcp\b|model context protocol|/ai-tools/", re.I), -15),
    # Pinned old API versions (/v2.1/, /v2.2/) are usually superseded pages.
    (re.compile(r"/v\d+\.\d+/", re.I), -8),
)


def _is_unhelpful_url(url: str) -> bool:
    """Pages that are never useful OAuth setup documentation (or are live endpoints)."""
    if _UNHELPFUL_URL.search(url):
        return True
    parsed = urlsplit(url)
    if _OAUTH_ENDPOINT_PATH.search(parsed.path) or "client_id=" in parsed.query:
        return True
    return False


def _dedupe_sources(sources: list["_RetrievedSource"]) -> list["_RetrievedSource"]:
    """Keep the first source for each URL.

    Sources are persisted per URL, so two entries for the same address (for
    example a searched page that is also a well-known metadata path) would
    otherwise share one persisted record and fail Stage 7 reconciliation.
    """
    kept: list[_RetrievedSource] = []
    urls: set[str] = set()
    for item in sources:
        if item.url in urls:
            continue
        kept.append(item)
        urls.add(item.url)
    return kept


def _scenario_description(scenario_input: Any) -> str | None:
    value = scenario_input.get("description") if isinstance(scenario_input, dict) else None
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())[:300]
    return value or None


def _research_intents(snapshot: dict[str, Any]) -> tuple[str, ...]:
    """Base intents plus one for the developer's own use case.

    "Upload videos" needs TikTok's Content Posting API, not just Login Kit; a
    search phrased around the scenario finds the product-specific API and its
    permission and audit rules.
    """
    description = snapshot.get("scenario_description")
    if not isinstance(description, str) or not description.strip():
        return RESEARCH_INTENTS
    return (
        *RESEARCH_INTENTS,
        "official API, OAuth scopes or permissions, and any app review or audit needed for this use case: "
        + description.strip(),
    )


def _research_score(url: str, title: str) -> int:
    text = f"{url} {title}"
    return sum(weight for pattern, weight in _RESEARCH_SIGNALS if pattern.search(text))


def _is_official_host(host: str, canonical_domain: str, trusted_host: str) -> bool:
    host = host.lower().rstrip(".")
    domain = canonical_domain.lower().rstrip(".")
    if domain.startswith("www."):
        domain = domain[4:]
    return (
        host == trusted_host
        or host == domain
        or (bool(domain) and host.endswith("." + domain))
    )


def _official_candidate(url: str, canonical_domain: str, trusted_host: str) -> str | None:
    try:
        classified = classify_application_input(url)
    except (TypeError, ValueError):
        return None
    if classified.kind != "url" or not classified.normalized_url:
        return None
    parsed = urlsplit(classified.normalized_url)
    if (
        parsed.scheme != "https" or not parsed.hostname
        or parsed.username is not None or parsed.password is not None
        or not _is_official_host(parsed.hostname, canonical_domain, trusted_host)
        or _is_unhelpful_url(classified.normalized_url)
    ):
        return None
    # An encoded "#" (%23) is a fragment that was escaped by a search result;
    # it points at the same page, so drop it with the real fragment.
    cleaned = re.sub(r"%23.*$", "", urldefrag(classified.normalized_url)[0], flags=re.I)
    return cleaned or None


def _category_for_page(url: str, title: str, excerpt: str) -> str:
    # Page title and URL are stronger deterministic signals than generic body text.
    category = _category_for(f"{url} {title}")
    if category:
        return category
    category = _category_for(excerpt[:1200])
    return category or "developer_overview"


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict):
        raise DocumentationDiscoveryError("A persisted JSON object is invalid.")
    return value


def _has_verified_developer_documentation_url(
    metadata: dict[str, Any],
    developer_url: Any,
    canonical_domain: str,
) -> bool:
    """Require the stored developer URL to match independently verified docs evidence."""
    if not isinstance(developer_url, str) or not developer_url.strip():
        return False
    try:
        target = classify_application_input(developer_url)
        if target.kind != "url" or not target.normalized_url:
            return False
        target_parts = urlsplit(target.normalized_url)
        target_host = (target_parts.hostname or "").lower().rstrip(".")
        if target_parts.scheme != "https" or not target_host or target_parts.username or target_parts.password:
            return False
    except (TypeError, ValueError):
        return False

    evidence_items = metadata.get("identity_evidence")
    if not isinstance(evidence_items, list):
        return False
    for item in evidence_items:
        if not isinstance(item, dict):
            continue
        if (
            item.get("evidence_type") != "official_developer_documentation"
            or item.get("source_authority") != "official"
            or item.get("verification_status") != "verified"
            or item.get("supports") != "canonical_domain"
            or item.get("observed_value") != canonical_domain
            or item.get("relationship") != "officially_linked_developer_documentation"
        ):
            continue
        source_url = item.get("source_url")
        if not isinstance(source_url, str) or not source_url.strip():
            continue
        try:
            source = classify_application_input(source_url)
            if source.kind != "url" or not source.normalized_url:
                continue
            source_parts = urlsplit(source.normalized_url)
            source_host = (source_parts.hostname or "").lower().rstrip(".")
            if (
                source_parts.scheme == "https"
                and source_host == target_host
                and not source_parts.username
                and not source_parts.password
            ):
                return True
        except (TypeError, ValueError):
            continue
    return False


def remap_discovery_source_ids(
    output: dict[str, Any],
    *,
    source_id_by_url: dict[str, str],
    source_id_by_internal_id: dict[str, str],
) -> None:
    """Replace temporary retrieval IDs with persisted IDs in both output paths."""
    for output_source in output.get("sources", []):
        if isinstance(output_source, dict):
            output_source["source_id"] = source_id_by_url.get(output_source.get("url"))

    assessment = output.get("agent_assessment")
    proposal = assessment.get("proposal") if isinstance(assessment, dict) else None
    source_assessments = proposal.get("source_assessments") if isinstance(proposal, dict) else None
    if isinstance(source_assessments, list):
        for item in source_assessments:
            if isinstance(item, dict):
                item["source_id"] = source_id_by_internal_id.get(item.get("source_id"))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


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


class DocumentationDiscoveryStage:
    """Discover and persist relevant documentation for one resolved application."""

    def __init__(
        self,
        repository: WorkerLeaseRepository,
        *,
        fetcher: Any = fetch_https_url,
        fetch_budget_seconds: float = 60.0,
        agent_client: Any | None = None,
        searcher: Any | None = None,
    ) -> None:
        self.repository = repository
        self.fetcher = fetcher
        # Targeted research (web search on official hosts, discovery metadata
        # and a gap-driven second round) runs only when a searcher is injected.
        self.searcher = searcher
        self.fetch_budget_seconds = (
            max(fetch_budget_seconds, RESEARCH_FETCH_BUDGET_SECONDS)
            if searcher is not None else fetch_budget_seconds
        )
        self.agent_client = agent_client

    async def __call__(self, lease: WorkerLease) -> DocumentationDiscoveryExecution:
        return await self.execute(lease)

    async def execute(self, lease: WorkerLease) -> DocumentationDiscoveryExecution:
        if not isinstance(lease, WorkerLease):
            raise TypeError("A valid in-memory worker lease is required.")

        snapshot, stage_run_id, attempt_number, started_at, started_event_id, existing_output = (
            await asyncio.to_thread(self._begin_stage, lease)
        )
        if existing_output is not None:
            discovery_status = existing_output.get("discovery_status", "completed")
            return DocumentationDiscoveryExecution(
                status="blocked" if discovery_status == "blocked" else "completed",
                source_count=len(existing_output.get("sources", [])),
                reason="already_completed",
                discovery_status=discovery_status,
            )

        developer_url = snapshot.get("developer_url")
        root_discovery_method = "verified_application_developer_url"
        if (
            not snapshot.get("developer_url_verified", False)
            and isinstance(snapshot.get("canonical_domain"), str)
            and snapshot["canonical_domain"].strip()
        ):
            # Prototype policy (12 Dec 2026): with no verified docs URL, start
            # from the resolved official homepage on the canonical domain and
            # follow its same-host documentation links instead of blocking.
            developer_url = f"https://{snapshot['canonical_domain'].strip().rstrip('.')}/"
            snapshot = {**snapshot, "developer_url_verified": True}
            root_discovery_method = "official_homepage_fallback"
        if not isinstance(developer_url, str) or not developer_url.strip():
            output = self._blocked_output(snapshot, "verified_developer_documentation_url_missing")
            await asyncio.to_thread(
                self._persist_result, lease, snapshot, stage_run_id, attempt_number,
                started_at, started_event_id, [], output, blocked=True,
            )
            return DocumentationDiscoveryExecution(
                "blocked", 0, "verified_developer_documentation_url_missing", "blocked"
            )

        parsed_base = urlsplit(developer_url)
        trusted_host = (parsed_base.hostname or "").lower().rstrip(".")
        if parsed_base.scheme != "https" or not trusted_host:
            output = self._blocked_output(snapshot, "verified_developer_documentation_url_invalid")
            await asyncio.to_thread(
                self._persist_result, lease, snapshot, stage_run_id, attempt_number,
                started_at, started_event_id, [], output, blocked=True,
            )
            return DocumentationDiscoveryExecution(
                "blocked", 0, "verified_developer_documentation_url_invalid", "blocked"
            )

        if not snapshot.get("developer_url_verified", False):
            reason = "verified_developer_documentation_evidence_missing"
            output = self._blocked_output(snapshot, reason)
            await asyncio.to_thread(
                self._persist_result, lease, snapshot, stage_run_id, attempt_number,
                started_at, started_event_id, [], output, blocked=True,
            )
            return DocumentationDiscoveryExecution("blocked", 0, reason, "blocked")

        budget = SourceFetchBudget(total_seconds=self.fetch_budget_seconds)
        sources: list[_RetrievedSource] = []
        try:
            root = await self._retrieve(
                developer_url, category_hint=None, relevance="high",
                discovery_method=root_discovery_method, budget=budget,
                trusted_host=trusted_host,
            )
            sources.append(root)
            root_page = self._parse_retrieved(root, budget=None)
            if root_page is not None:
                links = _discover_links(root_page, root.final_url or root.url, trusted_host)
                seen_urls = {root.url}
                for link in links:
                    if link.url in seen_urls:
                        continue
                    seen_urls.add(link.url)
                    if len(sources) >= MAX_SOURCE_PAGES:
                        break
                    if budget.remaining() <= 0:
                        break
                    source = await self._retrieve(
                        link.url, category_hint=link.category, relevance=link.relevance,
                        discovery_method="verified_developer_documentation_link", budget=budget,
                        trusted_host=trusted_host, fallback_title=link.label,
                    )
                    sources.append(source)
        except WorkerFetchError:
            # The root record is still retained when a transport failure occurs.
            if not sources:
                sources.append(self._failed_root(developer_url, "inaccessible"))
        except (ValueError, OSError, asyncio.TimeoutError):
            if not sources:
                sources.append(self._failed_root(developer_url, "inaccessible"))

        research_notes: list[str] = []
        await self._probe_docs_subdomains(snapshot, sources, budget, trusted_host, research_notes)
        if self.searcher is not None:
            await self._research(
                snapshot, sources, budget, trusted_host,
                intents=_research_intents(snapshot), max_pages=MAX_RESEARCH_PAGES,
                discovery_method="official_docs_search", notes=research_notes,
            )
            await self._fetch_discovery_metadata(snapshot, sources, budget, trusted_host)

        sources = _dedupe_sources(sources)
        output = self._build_output(snapshot, sources)
        output["agent_assessment"] = {
            "status": "not_configured",
            "limitations": ["documentation_discovery_agent_not_configured"],
        }
        if self.agent_client is not None:
            source_context = [
                {
                    "source_id": str(item.source_id),
                    "url": item.url,
                    "title": item.title,
                    "category": item.category,
                    "retrieval_status": item.retrieval_status,
                    "excerpt": (item.excerpt or "")[:MAX_AGENT_EXCERPT_CHARS],
                }
                for item in sources
            ]
            try:
                raw_agent = await self.agent_client("documentation_discovery", {
                    "contract_version": "documentation_discovery.agent_input.v1",
                    "application": {
                        "name": snapshot["canonical_name"],
                        "domain": snapshot["canonical_domain"],
                    },
                    "sources": source_context,
                    "allowed_coverage_gaps": list(_COVERAGE_CATEGORIES),
                })
                envelope = validate_agent_envelope(
                    raw_agent,
                    contract_version="agent.output.v1",
                    agent_name="documentation_discovery",
                )
                assessment = {
                    "status": envelope.status,
                    "limitations": list(envelope.limitations),
                    "review_questions": list(envelope.review_questions),
                }
                if envelope.status in {"completed", "partial", "needs_review"}:
                    proposal = validate_documentation_assessment(
                        envelope.result,
                        source_ids={item["source_id"] for item in source_context},
                        allowed_gaps=set(_COVERAGE_CATEGORIES),
                    )
                    assessment["proposal"] = proposal.model_dump(mode="json")
                output["agent_assessment"] = assessment
            except Exception as exc:
                # Discovery remains bounded and deterministic; a failed advisory
                # assessment cannot trigger additional crawling or source trust.
                output["agent_assessment"] = build_agent_failure_assessment(
                    "documentation_discovery", exc
                )

        # Act on the specialist's assessment: research the coverage gaps it
        # names with a bounded second search round, and drop pages it judged
        # not relevant so they do not dilute extraction or the guide.
        assessment = output.get("agent_assessment")
        proposal = assessment.get("proposal") if isinstance(assessment, dict) else None
        if isinstance(proposal, dict):
            questions = [
                item for item in proposal.get("research_questions", [])
                if isinstance(item, str) and item.strip()
            ][:MAX_GAP_QUESTIONS]
            if self.searcher is not None and questions:
                await self._research(
                    snapshot, sources, budget, trusted_host,
                    intents=tuple(questions), max_pages=MAX_GAP_PAGES,
                    discovery_method="research_question_search", notes=research_notes,
                )
            irrelevant = {
                item.get("source_id") for item in proposal.get("source_assessments", [])
                if isinstance(item, dict) and item.get("relevance") == "not_relevant"
            }
            if irrelevant:
                kept = [
                    item for index, item in enumerate(sources)
                    if index == 0 or str(item.source_id) not in irrelevant
                ]
                dropped = len(sources) - len(kept)
                if dropped:
                    research_notes.append(
                        f"{dropped} page(s) judged not relevant to OAuth setup were excluded."
                    )
                    sources = kept
                    proposal["source_assessments"] = [
                        item for item in proposal.get("source_assessments", [])
                        if not (isinstance(item, dict) and item.get("source_id") in irrelevant)
                    ]
        sources = _dedupe_sources(sources)
        if self.searcher is not None or research_notes:
            agent_assessment = output.get("agent_assessment")
            output = self._build_output(snapshot, sources)
            output["agent_assessment"] = agent_assessment
            output["research"] = {
                "searches_enabled": self.searcher is not None,
                "notes": research_notes,
            }

        await asyncio.to_thread(
            self._persist_result, lease, snapshot, stage_run_id, attempt_number,
            started_at, started_event_id, sources, output, blocked=False,
        )
        return DocumentationDiscoveryExecution(
            # Partial source coverage is still a completed execution: the stage
            # persisted its bounded findings and limitations successfully.
            status="completed",
            source_count=len(sources),
            reason=output["discovery_status"],
            discovery_status=output["discovery_status"],
        )

    async def _research(
        self,
        snapshot: dict[str, Any],
        sources: list[_RetrievedSource],
        budget: SourceFetchBudget,
        trusted_host: str,
        *,
        intents: tuple[str, ...],
        max_pages: int,
        discovery_method: str,
        notes: list[str],
    ) -> None:
        """Search for official pages on the provider's own hosts and fetch the best ones."""
        name = snapshot.get("canonical_name")
        domain = snapshot.get("canonical_domain") or trusted_host
        if not isinstance(name, str) or not name.strip():
            return
        searches = await asyncio.gather(
            *(self.searcher.search(name, search_intent=intent) for intent in intents),
            return_exceptions=True,
        )
        failed = sum(isinstance(result, BaseException) for result in searches)
        if failed:
            notes.append(f"{failed} of {len(intents)} documentation search(es) failed.")
        seen = {item.url for item in sources} | {
            item.canonical_url for item in sources if item.canonical_url
        } | {item.final_url for item in sources if item.final_url}
        ranked: dict[str, tuple[int, int, str]] = {}
        for intent_index, result in enumerate(searches):
            if isinstance(result, BaseException) or not result:
                continue
            for position, candidate in enumerate(result):
                url = _official_candidate(getattr(candidate, "url", ""), domain, trusted_host)
                if url is None or url in seen:
                    continue
                title = getattr(candidate, "title", "") or ""
                # Search rank matters; a page found by several intents ranks higher.
                score = _research_score(url, title) * 10 - position
                previous = ranked.get(url)
                bonus = 5 if previous else 0
                if previous is None or score + bonus > previous[0]:
                    ranked[url] = (score + bonus, intent_index, title)
        picks = sorted(ranked.items(), key=lambda item: (-item[1][0], item[0]))[:max_pages]
        fetched = 0
        for url, (_score, _intent, title) in picks:
            if len(sources) >= MAX_TOTAL_SOURCES or budget.remaining() <= 0:
                break
            host = (urlsplit(url).hostname or "").lower().rstrip(".")
            source = await self._retrieve(
                url, category_hint=None, relevance="high",
                discovery_method=discovery_method, budget=budget,
                trusted_host=host, fallback_title=title or None,
            )
            if source.retrieval_status == "retrieved":
                duplicate = any(
                    existing.content_hash and existing.content_hash == source.content_hash
                    for existing in sources
                )
                if duplicate:
                    continue
            sources.append(source)
            fetched += 1
        if fetched:
            notes.append(f"{fetched} page(s) added by {discovery_method.replace('_', ' ')}.")

    async def _probe_docs_subdomains(
        self,
        snapshot: dict[str, Any],
        sources: list[_RetrievedSource],
        budget: SourceFetchBudget,
        trusted_host: str,
        notes: list[str],
    ) -> None:
        """Try docs./developer./developers. when the starting page has almost no text.

        Some developer landing pages render only with JavaScript (developer.x.com),
        while the real reference lives on a sibling host (docs.x.com).
        """
        substantial = sum(
            1 for item in sources
            if item.retrieval_status == "retrieved" and len(item.excerpt or "") >= THIN_PAGE_CHARS
        )
        if substantial >= 2:
            return
        domain = (snapshot.get("canonical_domain") or trusted_host or "").lower().rstrip(".")
        bare = domain[4:] if domain.startswith("www.") else domain
        if not bare:
            return
        known = {url for item in sources for url in (item.url, item.canonical_url, item.final_url) if url}
        for prefix in DOCS_SUBDOMAIN_PREFIXES:
            host = f"{prefix}.{bare}"
            url = f"https://{host}/"
            if host == trusted_host or url in known:
                continue
            if len(sources) >= MAX_TOTAL_SOURCES or budget.remaining() <= 0:
                return
            root = await self._retrieve(
                url, category_hint=None, relevance="high",
                discovery_method="official_docs_subdomain", budget=budget,
                trusted_host=host,
            )
            if root.retrieval_status != "retrieved" or len(root.excerpt or "") < THIN_PAGE_CHARS:
                continue
            sources.append(root)
            added = 1
            links = _discover_links(root.page, root.final_url or root.url, host) if root.page else []
            targets = [(link.url, link.category, link.relevance, link.label) for link in links]
            if len(targets) < 2:
                # Docs sites that render their navigation with JavaScript often
                # publish an llms.txt index of every page (Mintlify, GitBook).
                targets += [
                    (url, None, "high", None) for url in await self._llms_txt_links(host, budget)
                ]
            for url, category, relevance, label in targets[:MAX_SUBDOMAIN_LINKS]:
                if url in known or len(sources) >= MAX_TOTAL_SOURCES or budget.remaining() <= 0:
                    continue
                known.add(url)
                sources.append(await self._retrieve(
                    url, category_hint=category, relevance=relevance,
                    discovery_method="official_docs_subdomain", budget=budget,
                    trusted_host=host, fallback_title=label,
                ))
                added += 1
            notes.append(f"{added} page(s) added from {host}.")
            return

    async def _llms_txt_links(self, host: str, budget: SourceFetchBudget) -> list[str]:
        """OAuth-related page URLs on this host listed in its /llms.txt index."""
        try:
            response = await self.fetcher(
                f"https://{host}/llms.txt", budget=budget,
                allowed_redirect_hosts=frozenset({host}),
            )
        except (WorkerFetchError, ValueError, OSError, asyncio.TimeoutError):
            return []
        if not 200 <= response.status_code < 300 or not response.body:
            return []
        text = response.body[:MAX_PARSED_BYTES].decode("utf-8", errors="ignore")
        picked: list[str] = []
        for match in re.finditer(r"https://[^\s)\]>\"']+", text):
            url = match.group(0).rstrip(".,")
            try:
                parsed = urlsplit(url)
            except ValueError:
                continue
            if parsed.path.endswith(".md") and not parsed.query and not parsed.fragment:
                # llms.txt points at Markdown twins; the HTML page has no suffix.
                url = url[:-3]
                parsed = urlsplit(url)
            if (parsed.hostname or "").lower() != host or url in picked:
                continue
            if LLMS_TXT_KEYWORDS.search(parsed.path):
                picked.append(url)
        # Prefer OAuth pages over general auth/token pages.
        picked.sort(key=lambda url: 0 if "oauth" in url.lower() else 1)
        return picked[:MAX_SUBDOMAIN_LINKS]

    async def _fetch_discovery_metadata(
        self,
        snapshot: dict[str, Any],
        sources: list[_RetrievedSource],
        budget: SourceFetchBudget,
        trusted_host: str,
    ) -> None:
        """Fetch standard OAuth/OpenID discovery metadata from the provider's hosts."""
        domain = (snapshot.get("canonical_domain") or "").lower().rstrip(".")
        bare = domain[4:] if domain.startswith("www.") else domain
        hosts = []
        # Identity providers often serve discovery metadata from a dedicated
        # sign-in host (for example accounts.google.com).
        for host in (
            domain, trusted_host,
            *(f"{prefix}.{bare}" for prefix in ("accounts", "auth", "login", "oauth") if bare),
        ):
            if host and host not in hosts:
                hosts.append(host)
        for host in hosts:
            for path in WELL_KNOWN_PATHS:
                if len(sources) >= MAX_TOTAL_SOURCES or budget.remaining() <= 0:
                    return
                known = {url for item in sources for url in (item.url, item.canonical_url, item.final_url) if url}
                if f"https://{host}{path}" in known:
                    return  # already retrieved, for example by a search result
                source = await self._retrieve(
                    f"https://{host}{path}", category_hint="provider_configuration",
                    relevance="high", discovery_method="oauth_discovery_metadata",
                    budget=budget, trusted_host=host,
                    fallback_title=f"{host} OAuth/OpenID discovery metadata",
                )
                if source.retrieval_status == "retrieved":
                    sources.append(source)
                    return  # one metadata document is enough

    def _parse_retrieved(self, source: _RetrievedSource, budget: SourceFetchBudget | None) -> _Page | None:
        # The body is parsed during _retrieve; this method is retained as a
        # narrow seam for tests and returns the bounded parsed page cache.
        return source.page

    async def _retrieve(
        self,
        url: str,
        *,
        category_hint: str | None,
        relevance: str,
        discovery_method: str,
        budget: SourceFetchBudget,
        trusted_host: str,
        fallback_title: str | None = None,
    ) -> _RetrievedSource:
        source_id = uuid4()
        try:
            response = await self.fetcher(
                url,
                budget=budget,
                allowed_redirect_hosts=frozenset({trusted_host}),
            )
        except (WorkerFetchError, ValueError, OSError, asyncio.TimeoutError):
            return _RetrievedSource(
                source_id, url, fallback_title or url, category_hint or "developer_overview",
                relevance, "inaccessible", None, None, None, None, None, None, discovery_method,
            )

        try:
            final_url = urlsplit(response.final_url)
            final_host = (final_url.hostname or "").lower().rstrip(".")
        except ValueError:
            final_host = ""
            final_url = urlsplit("https://invalid.invalid/")
        if final_url.scheme != "https" or final_host != trusted_host:
            return _RetrievedSource(
                source_id, url, fallback_title or url, category_hint or "developer_overview",
                relevance, "failed", response.status_code,
                response.headers.get("content-type"), None, None, None, None, discovery_method,
            )

        content_type = response.headers.get("content-type")
        is_success = 200 <= response.status_code < 300
        is_html = bool(content_type and (
            "text/html" in content_type.lower() or "application/xhtml+xml" in content_type.lower()
        ))
        is_json = bool(content_type and "json" in content_type.lower())
        if is_success and is_json and "/.well-known/" in url:
            try:
                document = json.loads(response.body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                document = None
            if isinstance(document, dict) and any(
                key in document for key in ("authorization_endpoint", "token_endpoint", "issuer")
            ):
                excerpt = json.dumps(document, ensure_ascii=False, separators=(", ", ": "))[:MAX_EXCERPT_CHARS]
                return _RetrievedSource(
                    source_id, url, fallback_title or url, category_hint or "provider_configuration",
                    relevance, "retrieved", response.status_code, content_type, None,
                    _timestamp(_utc_now()), sha256(response.body).hexdigest(), excerpt,
                    discovery_method, final_url=response.final_url, page=None,
                )
            return _RetrievedSource(
                source_id, url, fallback_title or url, category_hint or "provider_configuration",
                relevance, "failed", response.status_code, content_type,
                None, None, None, None, discovery_method,
            )
        page = _parse_documentation(response.body) if is_success and is_html else None
        category = category_hint or (
            _category_for_page(url, page.title, page.body_text) if page else "developer_overview"
        )
        title = (page.title if page and page.title else fallback_title) or url
        canonical_url = None
        if page and page.canonical_url:
            canonical_url = _normalise_candidate_url(
                page.canonical_url,
                response.final_url,
                trusted_host,
            )
        retrieved_at = _timestamp(_utc_now())
        status = "retrieved" if page is not None else (
            "partially_retrieved" if is_success else "failed"
        )
        body_hash = sha256(response.body).hexdigest() if response.body else None
        excerpt = page.body_text if page else None
        source = _RetrievedSource(
            source_id, url, title, category, relevance, status, response.status_code,
            content_type, canonical_url, retrieved_at, body_hash, excerpt, discovery_method,
            final_url=response.final_url, page=page,
        )
        return source

    def _failed_root(self, url: str, status: str) -> _RetrievedSource:
        return _RetrievedSource(
            uuid4(), url, url, "developer_overview", "high", status, None, None,
            None, None, None, None, "verified_application_developer_url",
        )

    def _blocked_output(self, snapshot: dict[str, Any], reason: str) -> dict[str, Any]:
        return {
            "contract_version": OUTPUT_CONTRACT,
            "discovery_status": "blocked",
            "application": {
                "application_id": str(snapshot["application_id"]),
                "canonical_name": snapshot["canonical_name"],
                "canonical_domain": snapshot["canonical_domain"],
            },
            "sources": [],
            "coverage": {category: "not_found" for category in _COVERAGE_CATEGORIES},
            "limitations": [reason],
        }

    def _build_output(
        self, snapshot: dict[str, Any], sources: list[_RetrievedSource]
    ) -> dict[str, Any]:
        coverage: dict[str, str] = {}
        for category in _COVERAGE_CATEGORIES:
            matching = [item for item in sources if item.category == category]
            if any(item.retrieval_status == "retrieved" for item in matching):
                coverage[category] = "found"
            elif any(item.retrieval_status in {"inaccessible", "failed", "partially_retrieved"} for item in matching):
                coverage[category] = "inaccessible"
            else:
                coverage[category] = "not_found"
        successful = sum(item.retrieval_status == "retrieved" for item in sources)
        failed = len(sources) - successful
        discovery_status = "completed" if successful and not failed else (
            "partial" if successful or sources else "partial"
        )
        limitations = []
        if failed:
            limitations.append(f"{failed} discovered source(s) could not be fully retrieved.")
        if not any(value == "found" for value in coverage.values()):
            limitations.append("No relevant documentation page was successfully parsed.")
        return {
            "contract_version": OUTPUT_CONTRACT,
            "discovery_status": discovery_status,
            "application": {
                "application_id": str(snapshot["application_id"]),
                "canonical_name": snapshot["canonical_name"],
                "canonical_domain": snapshot["canonical_domain"],
            },
            "sources": [
                {
                    "source_id": str(item.source_id),
                    "url": item.url,
                    "canonical_url": item.canonical_url,
                    "title": item.title,
                    "category": item.category,
                    "authority": "official",
                    "relevance": item.relevance,
                    "retrieval_status": item.retrieval_status,
                    "http_status": item.http_status,
                    "content_type": item.content_type,
                    "retrieved_at": item.retrieved_at,
                    "content_hash": item.content_hash,
                    "excerpt_truncated": bool(item.page and item.page.body_truncated),
                    "discovery_method": item.discovery_method,
                }
                for item in sources
            ],
            "coverage": coverage,
            "limitations": limitations,
        }

    def _begin_stage(
        self, lease: WorkerLease
    ) -> tuple[dict[str, Any], UUID, int, datetime, UUID, dict[str, Any] | None]:
        with self.repository.fenced_transaction(lease) as connection:
            row = connection.execute(
                """
                SELECT r.investigation_id,r.execution_mode,i.application_id,
                       a.canonical_name,a.canonical_domain,a.developer_url,a.metadata,
                       i.scenario_input
                FROM private.oauth_investigation_runs r
                JOIN private.oauth_investigations i ON i.id=r.investigation_id
                LEFT JOIN private.oauth_applications a ON a.id=i.application_id
                WHERE r.id=%s
                FOR UPDATE OF r,i
                """,
                (lease.run_id,),
            ).fetchone()
            if row is None:
                raise DocumentationDiscoveryError("The leased investigation run was not found.")
            investigation_id, execution_mode, application_id, canonical_name, canonical_domain, developer_url, app_metadata, scenario_input = row
            if application_id is None or canonical_name is None:
                raise DocumentationDiscoveryError("Application Resolution must complete before Documentation Discovery.")
            metadata = _json_object(app_metadata)
            if metadata.get("identity_policy_version") != "domain.v1":
                raise DocumentationDiscoveryError("The linked application does not have verified identity evidence.")
            if not isinstance(metadata.get("identity_evidence"), list) or not metadata["identity_evidence"]:
                raise DocumentationDiscoveryError("The linked application identity evidence is missing.")
            developer_url_verified = _has_verified_developer_documentation_url(
                metadata, developer_url, canonical_domain
            )
            trace = connection.execute(
                """
                SELECT trace_id FROM private.oauth_investigation_events
                WHERE run_id=%s ORDER BY sequence_number LIMIT 1
                """,
                (lease.run_id,),
            ).fetchone()
            if trace is None:
                raise DocumentationDiscoveryError("The investigation trace context is missing.")
            trace_id = UUID(str(trace[0]))
            existing = connection.execute(
                """
                SELECT id,attempt_number,status,started_at,output_json
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name=%s
                ORDER BY attempt_number DESC LIMIT 1 FOR UPDATE
                """,
                (lease.run_id, STAGE_NAME),
            ).fetchone()
            if existing and existing[4] is not None:
                return (
                    {
                        "application_id": UUID(str(application_id)),
                        "canonical_name": canonical_name,
                        "canonical_domain": canonical_domain,
                        "developer_url": developer_url,
                        "developer_url_verified": developer_url_verified,
                        "investigation_id": UUID(str(investigation_id)),
                        "execution_mode": execution_mode,
                        "trace_id": trace_id,
                    },
                    UUID(str(existing[0])), int(existing[1]), existing[3], UUID(int=0),
                    _json_object(existing[4]) if existing[4] else {},
                )
            if existing and existing[2] is None and existing[3] is not None:
                stage_run_id = UUID(str(existing[0]))
                attempt_number = int(existing[1])
                started_at = existing[3]
                started_event = connection.execute(
                    """
                    SELECT event_id FROM private.oauth_investigation_events
                    WHERE run_id=%s AND stage_run_id=%s AND event_type='stage.started'
                    ORDER BY sequence_number LIMIT 1
                    """,
                    (lease.run_id, stage_run_id),
                ).fetchone()
                if started_event is None:
                    raise DocumentationDiscoveryError("An active documentation stage is missing its start event.")
                started_event_id = UUID(str(started_event[0]))
            else:
                attempt_number = 1 if existing is None else int(existing[1]) + 1
                started_at = _utc_now()
                stage_input = {
                    "contract_version": INPUT_CONTRACT,
                    "application_id": str(application_id),
                    "canonical_name": canonical_name,
                    "canonical_domain": canonical_domain,
                    "developer_url": developer_url,
                    "discovery_limits": {
                        "max_source_pages": MAX_SOURCE_PAGES,
                        "max_discovered_links": MAX_DISCOVERED_LINKS,
                        "max_parsed_anchors": MAX_PARSED_ANCHORS,
                        "fetch_budget_seconds": self.fetch_budget_seconds,
                    },
                }
                inserted = connection.execute(
                    """
                    INSERT INTO private.oauth_investigation_stage_runs
                        (run_id,stage_name,attempt_number,input_json,updated_at)
                    VALUES (%s,%s,%s,%s::jsonb,clock_timestamp()) RETURNING id
                    """,
                    (lease.run_id, STAGE_NAME, attempt_number,
                     json.dumps(stage_input, ensure_ascii=False, separators=(",", ":"))),
                ).fetchone()
                if inserted is None:
                    raise DocumentationDiscoveryError("The documentation stage row was not created.")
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
                    raise DocumentationDiscoveryError("A new documentation stage start event unexpectedly replayed.")
            snapshot = {
                "application_id": UUID(str(application_id)),
                "canonical_name": canonical_name,
                "canonical_domain": canonical_domain,
                "developer_url": developer_url,
                "developer_url_verified": developer_url_verified,
                "investigation_id": UUID(str(investigation_id)),
                "execution_mode": execution_mode,
                "trace_id": trace_id,
                "scenario_description": _scenario_description(scenario_input),
            }
            return snapshot, stage_run_id, attempt_number, started_at, started_event_id, None

    def _persist_result(
        self,
        lease: WorkerLease,
        snapshot: dict[str, Any],
        stage_run_id: UUID,
        attempt_number: int,
        started_at: datetime,
        started_event_id: UUID,
        sources: list[_RetrievedSource],
        output: dict[str, Any],
        *,
        blocked: bool,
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
                raise DocumentationDiscoveryError("The documentation stage row disappeared before persistence.")
            source_id_by_url: dict[str, str] = {}
            source_id_by_internal_id: dict[str, str] = {}
            for source in sources:
                metadata = {
                    "contract_version": OUTPUT_CONTRACT,
                    "discovery_method": source.discovery_method,
                    "document_category": source.category,
                    "relevance": source.relevance,
                    "content_type": source.content_type,
                    "excerpt_truncated": bool(source.page and source.page.body_truncated),
                    "excerpt_strategy": "relevance_sampled" if source.page and source.page.body_truncated else "full_page_text",
                    "extraction_status": (
                        "completed" if source.retrieval_status == "retrieved"
                        else "partial" if source.retrieval_status == "partially_retrieved"
                        else "not_available"
                    ),
                }
                inserted_source = connection.execute(
                    """
                    INSERT INTO private.oauth_guide_sources
                        (investigation_id,run_id,stage_run_id,source_url,canonical_url,
                         title,source_authority,retrieval_status,http_status,retrieved_at,
                         content_hash,content_excerpt,metadata)
                    VALUES (%s,%s,%s,%s,%s,%s,'official',%s,%s,%s,%s,%s,%s::jsonb)
                    RETURNING id
                    """,
                    (
                        snapshot["investigation_id"], lease.run_id, stage_run_id,
                        source.url, source.canonical_url, source.title,
                        source.retrieval_status, source.http_status, source.retrieved_at,
                        source.content_hash, source.excerpt,
                        json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
                    ),
                ).fetchone()
                if inserted_source is None:
                    raise DocumentationDiscoveryError("A discovered source could not be persisted.")
                source_key = str(inserted_source[0])
                source_id_by_url[source.url] = source_key
                source_id_by_internal_id[str(source.source_id)] = source_key
                _append_event(
                    connection, lease,
                    _stage_event(
                        lease=lease, trace_id=snapshot["trace_id"],
                        event_type="source.discovered", stage_run_id=stage_run_id,
                        parent_event_id=started_event_id,
                        payload={
                            "source_key": source_key,
                            "url": source.url,
                            "authority": "official",
                            "relevance": source.relevance,
                        },
                        idempotency_key=f"documentation-source-discovered:{source_key}",
                    ),
                )
                if source.retrieval_status == "retrieved":
                    event_type = "source.retrieved"
                    event_payload = {
                        "source_key": source_key,
                        "url": source.url,
                        "retrieval_status": "retrieved",
                        "http_status": source.http_status or 200,
                        "content_type": source.content_type or "unknown",
                    }
                elif source.retrieval_status == "partially_retrieved":
                    # Migration 003 explicitly distinguishes this from
                    # source.retrieved; that event only accepts "retrieved".
                    event_type = "source.partially_retrieved"
                    event_payload = {
                        "source_key": source_key,
                        "url": source.url,
                        "retrieval_status": "partially_retrieved",
                        "http_status": source.http_status or 0,
                        "content_type": source.content_type or "unknown",
                    }
                else:
                    event_type = (
                        "source.inaccessible"
                        if source.retrieval_status == "inaccessible"
                        else "source.failed"
                    )
                    event_payload = {
                        "source_key": source_key,
                        "url": source.url,
                        "retrieval_status": source.retrieval_status,
                    }
                _append_event(
                    connection, lease,
                    _stage_event(
                        lease=lease, trace_id=snapshot["trace_id"],
                        event_type=event_type, stage_run_id=stage_run_id,
                        parent_event_id=started_event_id,
                        payload=event_payload,
                        idempotency_key=f"documentation-source-{source.retrieval_status}:{source_key}",
                    ),
                )

            remap_discovery_source_ids(
                output,
                source_id_by_url=source_id_by_url,
                source_id_by_internal_id=source_id_by_internal_id,
            )

            connection.execute(
                """
                UPDATE private.oauth_investigation_stage_runs
                SET output_json=%s::jsonb,updated_at=clock_timestamp()
                WHERE id=%s AND run_id=%s
                """,
                (json.dumps(output, ensure_ascii=False, separators=(",", ":")), stage_run_id, lease.run_id),
            )
            completed_at = _utc_now()
            duration_ms = max(0, int((_utc_now() - started_at).total_seconds() * 1000))
            if blocked:
                _append_event(
                    connection, lease,
                    _stage_event(
                        lease=lease, trace_id=snapshot["trace_id"],
                        event_type="stage.blocked", stage_run_id=stage_run_id,
                        parent_event_id=started_event_id,
                        payload={
                            "stage_name": STAGE_NAME,
                            "attempt_number": attempt_number,
                            "stage_status": "blocked",
                            "blocking_reason": output["limitations"][0],
                            "description": "Documentation Discovery cannot proceed without a verified developer documentation URL.",
                        },
                        idempotency_key=f"stage-blocked:{stage_run_id}",
                        timestamp=completed_at,
                    ),
                )
            else:
                _append_event(
                    connection, lease,
                    _stage_event(
                        lease=lease, trace_id=snapshot["trace_id"],
                        event_type="stage.completed", stage_run_id=stage_run_id,
                        parent_event_id=started_event_id,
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
