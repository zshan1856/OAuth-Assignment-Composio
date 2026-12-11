"""Controlled live identity smoke test with sanitized, read-only diagnostics."""
from __future__ import annotations

import argparse
from hashlib import sha256
import asyncio
import json
import sys
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from .official_identity import (
    OfficialIdentityVerifier,
    OpenAIResponsesWebSearch,
    OpenAIWebSearchError,
    SearchSource,
    _candidate_home_urls,
    _contains_name,
    _developer_urls,
    _documentation_hint_hosts,
    _GENERIC_NAMES,
    _homepage_identity,
    _homepage_matches_expected_product,
    _homepage_product_match_diagnostics,
    _homepage_redirect_is_safe,
    _docs_redirect_is_safe,
    _docs_canonical_is_safe,
    _developer_page_matches,
    _developer_page_identity_diagnostics,
    _developer_page_has_conflicting_identity,
    _developer_documentation_diagnostics,
    _documentation_links_back_to_application,
    _first_party_documentation_link_diagnostics,
    _is_developer_documentation,
    _is_developer_portal,
    _DISCOVERY_INTENTS,
    MAX_SEARCH_QUERIES,
    MAX_SEARCH_SOURCES,
    _is_html_success,
    _normalize_name,
    _parse_html,
)
from ..api1_input_classification import classify_application_input
from ..network_policy import normalize_dns_hostname
from .safe_http import fetch_https_url


class _StaticSearch:
    """Reuse the completed search without issuing another request."""

    def __init__(self, sources: tuple[SearchSource, ...]) -> None:
        self.sources = sources

    async def search(
        self,
        _application_name: str,
        *,
        search_intent: str | None = None,
    ) -> tuple[SearchSource, ...]:
        # The smoke test reuses one completed discovery batch for all
        # verifier intents; it must not issue additional live searches.
        return self.sources


class _DiagnosticFetcher:
    """Record bounded fetch metadata only; never retain response bodies."""

    def __init__(
        self,
        fetcher: Callable[..., Any],
        candidate_urls: list[str],
        expected_name: str | None,
        homepage_url_overrides: dict[str, str] | None = None,
        preferred_documentation_hosts: frozenset[str] = frozenset(),
    ) -> None:
        self.fetcher = fetcher
        self.homepage_url_overrides = homepage_url_overrides or {}
        self.preferred_documentation_hosts = preferred_documentation_hosts
        self.candidate_urls = set(candidate_urls)
        self.candidate_hosts = {urlsplit(item).hostname or "" for item in candidate_urls}
        self.expected_name = expected_name
        self.records: list[dict[str, Any]] = []
        self.active_candidate: str | None = None
        self.homepages_seen: set[str] = set()
        self.canonical_names: dict[str, str] = {}
        self.canonical_domains: dict[str, str] = {}
        self.first_party_documentation_links: dict[str, tuple[Any, ...]] = {}

    async def __call__(self, url: str, *, budget: Any) -> Any:
        requested_host = urlsplit(url).hostname or "unknown"
        # Match the exact candidate origin URL. Documentation links may share
        # a candidate hostname but must not be misclassified as homepages.
        is_candidate_homepage = (
            url in self.candidate_urls and requested_host not in self.homepages_seen
        )
        if is_candidate_homepage:
            self.active_candidate = requested_host
            self.homepages_seen.add(requested_host)
            stage = "homepage"
        else:
            stage = "documentation"
        candidate_domain = self.active_candidate or requested_host

        fetch_url = self.homepage_url_overrides.get(url, url) if is_candidate_homepage else url
        try:
            response = await self.fetcher(fetch_url, budget=budget)
        except Exception as exc:
            self.records.append({
                "candidate_domain": candidate_domain,
                "stage": stage,
                "requested_domain": requested_host,
                "requested_url_fingerprint": sha256(fetch_url.encode("utf-8")).hexdigest(),
                "final_url_fingerprint": None,
                "fetch_status": "failed",
                "error_type": type(exc).__name__,
            })
            raise

        final_url = getattr(response, "final_url", "")
        final_host = urlsplit(final_url).hostname
        record = {
            "candidate_domain": candidate_domain,
            "stage": stage,
            "requested_domain": requested_host,
            "requested_url_fingerprint": sha256(url.encode("utf-8")).hexdigest(),
            "final_url_fingerprint": sha256(final_url.encode("utf-8")).hexdigest() if final_url else None,
            "fetch_status": "completed",
            "http_status": getattr(response, "status_code", None),
            "content_type": _safe_content_type(getattr(response, "headers", {})),
            "final_domain": final_host,
            "html_success": _is_html_success(response),
        }
        if stage == "homepage":
            record["redirect_safe"] = _homepage_redirect_is_safe(response)
            record.update(_homepage_check_diagnostics(response, self.expected_name))
            page = _parse_html(getattr(response, "body", b""))
            if page is not None:
                identity = _homepage_identity(
                    response, page, expected_name=self.expected_name
                )
                if identity is not None:
                    canonical_name, canonical_domain, _website = identity
                    self.canonical_names[candidate_domain] = canonical_name
                    self.canonical_domains[candidate_domain] = canonical_domain
                    self.first_party_documentation_links[candidate_domain] = _developer_urls(
                        response.final_url,
                        page,
                        canonical_domain,
                        preferred_hosts=self.preferred_documentation_hosts,
                    )
        else:
            same_host = (
                isinstance(final_host, str)
                and final_host.casefold() == requested_host.casefold()
            )
            record["redirect_requires_reciprocal_verification"] = not same_host
            canonical_name = self.canonical_names.get(candidate_domain)
            canonical_domain = self.canonical_domains.get(candidate_domain)
            provenance_checks = {
                "first_party_source_url_valid": False,
                "first_party_source_domain_match": False,
                "first_party_target_url_valid": False,
                "first_party_requested_url_match": False,
                "first_party_documentation_hint_match": False,
            }
            if canonical_domain:
                for link in self.first_party_documentation_links.get(candidate_domain, ()):
                    candidate_checks = _first_party_documentation_link_diagnostics(
                        link, url, canonical_domain
                    )
                    if all(candidate_checks.values()):
                        provenance_checks = candidate_checks
                        break
                    # Preserve the most informative failed check set without
                    # exposing the source URL, target URL, or anchor text.
                    if any(candidate_checks.values()):
                        provenance_checks = candidate_checks
            first_party_link_verified = all(provenance_checks.values())
            record.update(_documentation_page_diagnostics(
                response,
                canonical_name=canonical_name,
                canonical_domain=canonical_domain,
                requested_url=url,
                first_party_link_verified=first_party_link_verified,
            ))
            record.update(provenance_checks)
        self.records.append(record)
        return response


def _homepage_check_diagnostics(
    response: Any,
    expected_name: str | None,
) -> dict[str, Any]:
    """Return bounded reason codes and counts; never expose source-page content."""
    status = getattr(response, "status_code", None)
    content_type = _safe_content_type(getattr(response, "headers", {}))
    if status == 429:
        return {"homepage_check_status": "failed", "homepage_rejection_reason": "homepage_rate_limited"}
    if status == 403:
        return {"homepage_check_status": "failed", "homepage_rejection_reason": "homepage_access_denied"}
    if isinstance(status, int) and 500 <= status <= 599:
        return {"homepage_check_status": "failed", "homepage_rejection_reason": "homepage_upstream_error"}
    if status != 200:
        return {"homepage_check_status": "failed", "homepage_rejection_reason": "homepage_http_status_rejected"}
    if content_type != "text/html":
        return {"homepage_check_status": "failed", "homepage_rejection_reason": "homepage_content_type_rejected"}
    if not _homepage_redirect_is_safe(response):
        return {"homepage_check_status": "failed", "homepage_rejection_reason": "homepage_redirect_not_allowed"}

    page = _parse_html(getattr(response, "body", b""))
    if page is None:
        return {"homepage_check_status": "failed", "homepage_rejection_reason": "homepage_html_parse_failed"}
    declared_names = [
        value for value in (page.site_name, page.application_name, *page.jsonld_names)
        if isinstance(value, str) and value.strip()
    ]
    if not declared_names:
        return {"homepage_check_status": "failed", "homepage_rejection_reason": "homepage_brand_metadata_missing"}
    normalized_names = {_normalize_name(value) for value in declared_names}
    if len(normalized_names) > 1:
        return {
            "homepage_check_status": "failed",
            "homepage_rejection_reason": "homepage_brand_metadata_conflict",
            "homepage_brand_signal_count": len(normalized_names),
        }
    canonical_name = declared_names[0].strip()
    if _normalize_name(canonical_name) in _GENERIC_NAMES:
        return {"homepage_check_status": "failed", "homepage_rejection_reason": "homepage_brand_name_generic"}
    if expected_name and not _homepage_matches_expected_product(
        page,
        canonical_name=canonical_name,
        expected_name=expected_name,
    ):
        return {
            "homepage_check_status": "failed",
            "homepage_rejection_reason": "homepage_brand_name_mismatch",
            "homepage_identity_diagnostics": {
                "brand_metadata_present": True,
                "brand_metadata_conflict": False,
                "brand_name_generic": False,
                **_homepage_product_match_diagnostics(
                    page,
                    canonical_name=canonical_name,
                    expected_name=expected_name,
                ),
            },
        }
    if not page.title:
        return {"homepage_check_status": "failed", "homepage_rejection_reason": "homepage_title_missing"}
    if not _contains_name(page.title, canonical_name):
        return {"homepage_check_status": "failed", "homepage_rejection_reason": "homepage_title_brand_mismatch"}

    try:
        final_url = getattr(response, "final_url", "")
        final_host = normalize_dns_hostname(urlsplit(final_url).hostname or "")
        if page.canonical_url:
            canonical = classify_application_input(urljoin(final_url, page.canonical_url))
            if canonical.kind != "url" or not canonical.normalized_url:
                return {"homepage_check_status": "failed", "homepage_rejection_reason": "homepage_canonical_url_invalid"}
            canonical_host = normalize_dns_hostname(urlsplit(canonical.normalized_url).hostname or "")
            if canonical_host != final_host and not (
                final_host.startswith("www.") and canonical_host == final_host.removeprefix("www.")
            ):
                return {"homepage_check_status": "failed", "homepage_rejection_reason": "homepage_canonical_host_mismatch"}
    except (TypeError, ValueError):
        return {"homepage_check_status": "failed", "homepage_rejection_reason": "homepage_canonical_url_invalid"}

    identity = _homepage_identity(response, page, expected_name=expected_name)
    if identity is None:
        return {"homepage_check_status": "failed", "homepage_rejection_reason": "homepage_identity_checks_failed"}
    _name, canonical_domain, _website = identity
    recognized_links = len(page.developer_links)
    eligible_links = len(_developer_urls(response.final_url, page, canonical_domain))
    if recognized_links == 0:
        return {
            "homepage_check_status": "failed",
            "homepage_rejection_reason": "homepage_developer_link_not_found",
            "developer_link_count": 0,
            "eligible_developer_link_count": 0,
        }
    if eligible_links == 0:
        return {
            "homepage_check_status": "failed",
            "homepage_rejection_reason": "homepage_developer_link_targets_rejected",
            "developer_link_count": recognized_links,
            "eligible_developer_link_count": 0,
        }
    return {
        "homepage_check_status": "passed",
        "homepage_rejection_reason": None,
        "developer_link_count": recognized_links,
        "eligible_developer_link_count": eligible_links,
    }


def _documentation_page_diagnostics(
    response: Any,
    *,
    canonical_name: str | None,
    canonical_domain: str | None,
    requested_url: str,
    first_party_link_verified: bool = False,
) -> dict[str, Any]:
    """Report independent documentation checks without retaining page content."""
    if not _is_html_success(response):
        return {
            "title_present": False,
            "title_identity_match": False,
            "site_name_present": False,
            "site_name_identity_match": False,
            "application_name_present": False,
            "application_name_identity_match": False,
            "jsonld_name_present": False,
            "jsonld_identity_match": False,
            "heading_present": False,
            "heading_identity_match": False,
            "documentation_identity_match": False,
            "first_party_link_verified": first_party_link_verified,
            "documentation_identity_accepted": first_party_link_verified,
            "documentation_identity_match_mode": (
                "first_party_link" if first_party_link_verified else "no_match"
            ),
            "documentation_context_match": False,
            "technical_content_match": False,
            "canonical_check_status": "not_checked",
            "reciprocal_link_status": "not_checked",
            "documentation_rejection_reason": "documentation_fetch_or_content_type_failed",
        }

    page = _parse_html(getattr(response, "body", b""))
    if page is None:
        return {
            "title_present": False,
            "title_identity_match": False,
            "site_name_present": False,
            "site_name_identity_match": False,
            "application_name_present": False,
            "application_name_identity_match": False,
            "jsonld_name_present": False,
            "jsonld_identity_match": False,
            "documentation_identity_match": False,
            "first_party_link_verified": first_party_link_verified,
            "documentation_identity_accepted": first_party_link_verified,
            "documentation_identity_match_mode": (
                "first_party_link" if first_party_link_verified else "no_match"
            ),
            "documentation_context_match": False,
            "technical_content_match": False,
            "canonical_check_status": "not_checked",
            "reciprocal_link_status": "not_checked",
            "documentation_rejection_reason": "documentation_html_parse_failed",
        }

    final_url = getattr(response, "final_url", "")
    final_domain = urlsplit(final_url).hostname or ""
    identity_match = bool(
        canonical_name and _developer_page_matches(page, canonical_name)
    )
    identity_accepted = identity_match or (
        first_party_link_verified
        and not (
            canonical_name
            and _developer_page_has_conflicting_identity(page, canonical_name)
        )
    )
    identity_field_checks = (
        _developer_page_identity_diagnostics(page, canonical_name)
        if canonical_name else {
            "title_present": bool(page.title.strip()),
            "title_identity_match": False,
            "site_name_present": bool(page.site_name),
            "site_name_identity_match": False,
            "application_name_present": bool(page.application_name),
            "application_name_identity_match": False,
            "jsonld_name_present": bool(page.jsonld_names),
            "jsonld_identity_match": False,
            "heading_present": bool(page.headings),
            "heading_identity_match": False,
        }
    )
    content_checks = _developer_documentation_diagnostics(page, final_url)
    canonical_ok = bool(
        _docs_canonical_is_safe(page, final_url, final_domain)
    )
    canonical_status = (
        "not_declared" if not page.canonical_url
        else "passed" if canonical_ok
        else "failed"
    )

    try:
        requested_domain = normalize_dns_hostname(urlsplit(requested_url).hostname or "")
        normalized_final_domain = normalize_dns_hostname(final_domain)
    except ValueError:
        requested_domain = ""
        normalized_final_domain = ""
    same_host = bool(requested_domain and requested_domain == normalized_final_domain)
    if same_host:
        reciprocal_status = "not_required"
    elif canonical_name and canonical_domain:
        reciprocal_status = (
            "verified"
            if _documentation_links_back_to_application(
                page, final_url, canonical_name, canonical_domain
            )
            else "not_verified"
        )
    else:
        reciprocal_status = "not_checked"

    redirect_safe = bool(
        canonical_name and canonical_domain and _docs_redirect_is_safe(
            requested_url,
            final_url,
            page=page,
            canonical_name=canonical_name,
            canonical_domain=canonical_domain,
        )
    )
    record = {
        "documentation_identity_match": identity_match,
        "first_party_link_verified": first_party_link_verified,
        "documentation_identity_accepted": identity_accepted,
        "documentation_identity_match_mode": (
            "metadata_or_heading" if identity_match
            else "first_party_link" if first_party_link_verified
            else "no_match"
        ),
        **identity_field_checks,
        "documentation_context_match": content_checks["documentation_context_match"],
        "technical_content_match": content_checks["technical_content_match"],
        "canonical_check_status": canonical_status,
        "reciprocal_link_status": reciprocal_status,
        "documentation_redirect_safe": redirect_safe,
        "redirect_safe": redirect_safe,
        "redirect_verification_status": (
            "not_required" if reciprocal_status == "not_required"
            else "verified" if reciprocal_status == "verified" and redirect_safe
            else "not_verified" if reciprocal_status != "not_checked"
            else "not_checked"
        ),
    }
    if not identity_accepted:
        reason = "documentation_application_identity_mismatch"
    elif canonical_status == "failed":
        reason = "documentation_canonical_declaration_invalid"
    elif not content_checks["documentation_context_match"]:
        reason = "documentation_context_missing"
    elif not content_checks["technical_content_match"]:
        reason = "documentation_technical_content_missing"
    elif not redirect_safe:
        reason = "documentation_redirect_or_reciprocal_verification_failed"
    else:
        reason = None
    record["documentation_rejection_reason"] = reason
    return record


def _safe_content_type(headers: Any) -> str | None:
    if not isinstance(headers, dict):
        return None
    value = headers.get("content-type")
    if not isinstance(value, str):
        return None
    return value.split(";", 1)[0].strip().casefold()[:80]


def _candidate_diagnostics(
    candidate_urls: list[str],
    fetch_records: list[dict[str, Any]],
    verified_domain: str | None = None,
    verified_documentation_url: str | None = None,
    verifier_acceptance_basis: str | None = None,
) -> list[dict[str, Any]]:
    """Summarize attempts and identify the exact documentation page accepted by the verifier."""
    accepted_fingerprint = (
        sha256(verified_documentation_url.encode("utf-8")).hexdigest()
        if verified_documentation_url else None
    )
    diagnostics: list[dict[str, Any]] = []
    for candidate_url in candidate_urls:
        host = urlsplit(candidate_url).hostname or "unknown"
        records = [item for item in fetch_records if item["candidate_domain"] == host]
        homepage = next((item for item in records if item["stage"] == "homepage"), None)
        docs = [item for item in records if item["stage"] == "documentation"]
        accepted_doc = next((
            item for item in docs
            if accepted_fingerprint
            and item.get("final_url_fingerprint") == accepted_fingerprint
            and item.get("fetch_status") == "completed"
            and item.get("html_success")
            and item.get("redirect_safe")
        ), None)

        if homepage is None:
            reason = "homepage_not_fetched"
        elif homepage["fetch_status"] == "failed":
            reason = "homepage_fetch_failed"
        elif homepage.get("homepage_rejection_reason"):
            reason = homepage["homepage_rejection_reason"]
        elif not homepage.get("html_success") or not homepage.get("redirect_safe"):
            reason = "homepage_response_or_redirect_rejected"
        elif accepted_doc is not None and verified_domain and host.casefold() == verified_domain.casefold():
            reason = None
        elif not docs:
            reason = "linked_documentation_not_fetched"
        else:
            reason = next((
                item.get("documentation_rejection_reason")
                for item in docs
                if item.get("documentation_rejection_reason")
            ), "verified_documentation_fetch_not_identified")

        for item in docs:
            item["accepted_for_identity"] = item is accepted_doc
            item["accepted_by_verifier"] = item is accepted_doc
            if item is accepted_doc:
                item["acceptance_basis"] = (
                    verifier_acceptance_basis
                    or "exact_documentation_url_selected_by_deterministic_verifier"
                )
                item["diagnostic_provenance_match"] = (
                    item.get("first_party_link_verified") is True
                )
                item["diagnostic_identity_match"] = (
                    item.get("documentation_identity_match") is True
                )

        diagnostics.append({
            "candidate_domain": host,
            "verification_status": "verified" if reason is None else "needs_review",
            "homepage": homepage,
            "documentation_fetch_count": len(docs),
            "accepted_documentation_fetch": accepted_doc is not None,
            "documentation": docs,
            "rejection_reason": reason,
        })
    return diagnostics


async def run_identity_smoke(
    application_name: str,
    *,
    official_website_url: str | None = None,
    scenario_description: str | None = None,
    searcher: Any,
    fetcher: Callable[..., Any] = fetch_https_url,
) -> dict[str, Any]:
    """Run the frozen name + official homepage smoke contract without DB writes."""
    if not isinstance(application_name, str) or not application_name.strip():
        raise ValueError("Application name must be non-empty.")
    if official_website_url is not None and (
        not isinstance(official_website_url, str) or not official_website_url.strip()
    ):
        raise ValueError("Official website URL must be non-empty when supplied.")
    if scenario_description is not None and not isinstance(scenario_description, str):
        raise ValueError("Scenario description must be text when supplied.")

    submitted = application_name.strip()
    expected_name = submitted
    homepage_override: dict[str, str] = {}
    if official_website_url:
        parsed_homepage = classify_application_input(official_website_url.strip())
        if parsed_homepage.kind != "url" or not parsed_homepage.normalized_url:
            raise ValueError("Official website URL must be a valid HTTPS URL.")
        normalized_homepage = parsed_homepage.normalized_url
        homepage_host = normalize_dns_hostname(urlsplit(normalized_homepage).hostname or "")
        if not homepage_host:
            raise ValueError("Official website URL must include a valid hostname.")
        homepage_candidate = f"https://{homepage_host}/"
        homepage_override[homepage_candidate] = normalized_homepage
        search_name = submitted
    else:
        # Backward-compatible function mode for existing unit fixtures only.
        search_name = submitted

    # Exercise the same three focused searches as the production verifier.
    # Keep per-intent diagnostics host-only: no result paths, query strings,
    # titles, snippets, or page content are retained in smoke output.
    discovered: list[SearchSource] = []
    seen_sources: set[str] = set()
    discovery_diagnostics: list[dict[str, Any]] = []
    successful_searches = 0
    failed_searches = 0
    for intent in _DISCOVERY_INTENTS[:MAX_SEARCH_QUERIES]:
        try:
            batch = await searcher.search(search_name, search_intent=intent)
        except Exception as exc:
            failed_searches += 1
            discovery_diagnostics.append({
                "search_intent": intent,
                "status": "failed",
                "error_type": type(exc).__name__,
                "source_count": 0,
                "new_unique_source_count": 0,
                "candidate_domains": [],
            })
            continue

        # A completed search must honor the same tuple contract as the
        # production search adapter. Do not misreport malformed adapter output
        # as a transient search outage.
        if not isinstance(batch, tuple):
            raise OpenAIWebSearchError("Search adapter returned an invalid source collection.")

        successful_searches += 1
        unique_before = len(seen_sources)
        intent_domains: list[str] = []
        intent_seen: set[str] = set()
        for source in batch[:MAX_SEARCH_SOURCES]:
            if not isinstance(source, SearchSource):
                continue
            try:
                normalized = classify_application_input(source.url).normalized_url
                host = urlsplit(normalized or "").hostname
                if not normalized or not host:
                    continue
                host = normalize_dns_hostname(host)
            except (TypeError, ValueError):
                continue
            if host not in intent_seen:
                intent_seen.add(host)
                intent_domains.append(host)
            if normalized in seen_sources:
                continue
            seen_sources.add(normalized)
            discovered.append(SearchSource(normalized, source.title))
        discovery_diagnostics.append({
            "search_intent": intent,
            "status": "succeeded",
            "source_count": min(len(batch), MAX_SEARCH_SOURCES),
            "new_unique_source_count": len(seen_sources) - unique_before,
            "candidate_domains": intent_domains[:MAX_SEARCH_SOURCES],
        })
    sources_list = list(discovered[:MAX_SEARCH_SOURCES * MAX_SEARCH_QUERIES])
    if official_website_url:
        # The submitted homepage is a candidate seed, never proof. It is fetched
        # and checked by the same deterministic homepage and documentation rules.
        supplied_source = SearchSource(normalized_homepage, submitted)
        if all(item.url != supplied_source.url for item in sources_list):
            sources_list.insert(0, supplied_source)
    sources = tuple(sources_list)
    candidate_urls = _candidate_home_urls(
        sources, expected_name=expected_name or search_name
    )
    if successful_searches == 0:
        search_status = "failed"
    elif failed_searches:
        search_status = "partial"
    else:
        search_status = "succeeded"
    result: dict[str, Any] = {
        "search_status": search_status,
        "successful_search_count": successful_searches,
        "failed_search_count": failed_searches,
        "discovery_diagnostics": discovery_diagnostics,
        "candidate_source_count": len(sources),
        "eligible_homepage_candidate_count": len(candidate_urls),
        "excluded_candidate_source_count": max(0, len(sources) - len(candidate_urls)),
        "resolution_status": "needs_review",
        "resolution_reason": "no_search_sources",
        "identity": None,
        "candidate_diagnostics": [],
        "database_writes": 0,
        "queue_claims": 0,
    }
    if not sources:
        return result

    diagnostic_fetcher = _DiagnosticFetcher(
        fetcher,
        candidate_urls,
        expected_name,
        homepage_override,
        _documentation_hint_hosts(sources),
    )
    verifier = OfficialIdentityVerifier(
        searcher=_StaticSearch(sources),
        fetcher=diagnostic_fetcher,
    )
    identity = await verifier({"submitted_input": application_name.strip()})
    verified_domain = urlsplit(identity.website_url).hostname if identity else None
    verified_docs_host = urlsplit(identity.developer_url).hostname if identity else None
    documentation_evidence = next((
        item for item in (identity.evidence if identity else ())
        if item.get("evidence_type") == "official_developer_documentation"
    ), None)
    verifier_acceptance_basis = (
        documentation_evidence.get("relationship")
        if documentation_evidence else None
    )
    result["documentation_acceptance_basis"] = verifier_acceptance_basis
    result["candidate_diagnostics"] = _candidate_diagnostics(
        candidate_urls,
        diagnostic_fetcher.records,
        verified_domain,
        identity.developer_url if identity else None,
        verifier_acceptance_basis,
    )
    if identity is None:
        result["resolution_reason"] = "no_unique_official_identity_passed_checks"
        return result

    hostname = urlsplit(identity.website_url).hostname
    result.update({
        "resolution_status": "verified",
        "resolution_reason": "official_homepage_and_linked_developer_docs_verified",
        "identity": {
            "canonical_name": identity.canonical_name,
            "canonical_domain": hostname,
            "website_url": identity.website_url,
            "developer_url": identity.developer_url,
            "evidence_count": len(identity.evidence),
        },
    })
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Run one live OpenAI web-search identity smoke test. "
            "No database or worker queue is accessed."
        )
    )
    parser.add_argument(
        "application_name",
        help="Application or platform name (for example: WhatsApp Business Platform)",
    )
    parser.add_argument(
        "official_website_url",
        help="Official HTTPS homepage URL published by the application owner",
    )
    parser.add_argument(
        "--scenario-description",
        default=None,
        help="Optional integration scenario context; never used as identity proof",
    )
    args = parser.parse_args(argv)

    searcher = OpenAIResponsesWebSearch.from_environment()
    if searcher is None:
        print(json.dumps({
            "search_status": "not_run",
            "error": "OPENAI_API_KEY is not configured.",
        }), file=sys.stderr)
        return 2

    try:
        result = asyncio.run(run_identity_smoke(
            args.application_name,
            official_website_url=args.official_website_url,
            scenario_description=args.scenario_description,
            searcher=searcher,
        ))
    except OpenAIWebSearchError as exc:
        print(json.dumps({
            "search_status": "failed",
            "error": str(exc),
            "database_writes": 0,
            "queue_claims": 0,
        }), file=sys.stderr)
        return 3
    except (OSError, TimeoutError, ValueError) as exc:
        print(json.dumps({
            "search_status": "failed",
            "error": f"Smoke test could not complete: {type(exc).__name__}.",
            "database_writes": 0,
            "queue_claims": 0,
        }), file=sys.stderr)
        return 3

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
