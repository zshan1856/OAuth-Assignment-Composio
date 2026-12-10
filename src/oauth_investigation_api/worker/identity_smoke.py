"""Controlled live identity smoke test with sanitized, read-only diagnostics."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any, Callable
from urllib.parse import urlsplit

from .official_identity import (
    OfficialIdentityVerifier,
    OpenAIResponsesWebSearch,
    OpenAIWebSearchError,
    SearchSource,
    _candidate_home_urls,
    _homepage_redirect_is_safe,
    _is_html_success,
)
from .safe_http import fetch_https_url


class _StaticSearch:
    """Reuse the completed search without issuing another request."""

    def __init__(self, sources: tuple[SearchSource, ...]) -> None:
        self.sources = sources

    async def search(self, _application_name: str) -> tuple[SearchSource, ...]:
        return self.sources


class _DiagnosticFetcher:
    """Record bounded fetch metadata only; never retain response bodies."""

    def __init__(self, fetcher: Callable[..., Any], candidate_urls: list[str]) -> None:
        self.fetcher = fetcher
        self.candidate_hosts = {urlsplit(item).hostname or "" for item in candidate_urls}
        self.records: list[dict[str, Any]] = []
        self.active_candidate: str | None = None
        self.homepages_seen: set[str] = set()

    async def __call__(self, url: str, *, budget: Any) -> Any:
        requested_host = urlsplit(url).hostname or "unknown"
        if requested_host in self.candidate_hosts and requested_host not in self.homepages_seen:
            self.active_candidate = requested_host
            self.homepages_seen.add(requested_host)
            stage = "homepage"
        else:
            stage = "documentation"
        candidate_domain = self.active_candidate or requested_host

        try:
            response = await self.fetcher(url, budget=budget)
        except Exception as exc:
            self.records.append({
                "candidate_domain": candidate_domain,
                "stage": stage,
                "requested_domain": requested_host,
                "fetch_status": "failed",
                "error_type": type(exc).__name__,
            })
            raise

        final_host = urlsplit(getattr(response, "final_url", "")).hostname
        record = {
            "candidate_domain": candidate_domain,
            "stage": stage,
            "requested_domain": requested_host,
            "fetch_status": "completed",
            "http_status": getattr(response, "status_code", None),
            "content_type": _safe_content_type(getattr(response, "headers", {})),
            "final_domain": final_host,
            "html_success": _is_html_success(response),
        }
        if stage == "homepage":
            record["redirect_safe"] = _homepage_redirect_is_safe(response)
        else:
            same_host = (
                isinstance(final_host, str)
                and final_host.casefold() == requested_host.casefold()
            )
            record["redirect_safe"] = True if same_host else None
            record["redirect_requires_reciprocal_verification"] = not same_host
        self.records.append(record)
        return response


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
) -> list[dict[str, Any]]:
    """Summarize candidate verification without paths, query strings, or content."""
    diagnostics: list[dict[str, Any]] = []
    for candidate_url in candidate_urls:
        host = urlsplit(candidate_url).hostname or "unknown"
        records = [item for item in fetch_records if item["candidate_domain"] == host]
        homepage = next((item for item in records if item["stage"] == "homepage"), None)
        docs = [item for item in records if item["stage"] == "documentation"]

        if homepage is None:
            reason = "homepage_not_fetched"
        elif homepage["fetch_status"] == "failed":
            reason = "homepage_fetch_failed"
        elif not homepage.get("html_success") or not homepage.get("redirect_safe"):
            reason = "homepage_response_or_redirect_rejected"
        elif not docs:
            reason = "homepage_identity_or_developer_link_not_verified"
        elif not any(
            item["fetch_status"] == "completed"
            and item.get("html_success")
            and item.get("redirect_safe")
            for item in docs
        ):
            reason = "linked_documentation_fetch_or_redirect_rejected"
        else:
            reason = "documentation_identity_or_technical_content_not_verified"

        if verified_domain and host.casefold() == verified_domain.casefold():
            reason = None

        diagnostics.append({
            "candidate_domain": host,
            "verification_status": "verified" if reason is None else "needs_review",
            "homepage": homepage,
            "documentation_fetch_count": len(docs),
            "documentation": docs,
            "rejection_reason": reason,
        })
    return diagnostics


async def run_identity_smoke(
    application_name: str,
    *,
    searcher: Any,
    fetcher: Callable[..., Any] = fetch_https_url,
) -> dict[str, Any]:
    """Run one search and deterministic verification without database writes."""
    if not isinstance(application_name, str) or not application_name.strip():
        raise ValueError("Application name or website must be non-empty.")

    sources = await searcher.search(application_name.strip())
    if not isinstance(sources, tuple):
        raise OpenAIWebSearchError("Search adapter returned an invalid source collection.")

    candidate_urls = _candidate_home_urls(sources)
    result: dict[str, Any] = {
        "search_status": "succeeded",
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

    diagnostic_fetcher = _DiagnosticFetcher(fetcher, candidate_urls)
    verifier = OfficialIdentityVerifier(
        searcher=_StaticSearch(sources),
        fetcher=diagnostic_fetcher,
    )
    identity = await verifier({"submitted_input": application_name.strip()})
    verified_domain = urlsplit(identity.website_url).hostname if identity else None
    for record in diagnostic_fetcher.records:
        if record.get("stage") == "documentation" and record.get("redirect_requires_reciprocal_verification"):
            record["redirect_verification_status"] = (
                "verified" if identity is not None else "not_verified"
            )
            if identity is not None and verified_domain:
                record["redirect_safe"] = True
    result["candidate_diagnostics"] = _candidate_diagnostics(
        candidate_urls, diagnostic_fetcher.records, verified_domain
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
        "application",
        help="Application name or HTTPS website to investigate (for example: Slack)",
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
        result = asyncio.run(run_identity_smoke(args.application, searcher=searcher))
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
