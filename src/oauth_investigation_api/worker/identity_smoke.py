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
    """Record only bounded, sanitized fetch metadata; never retain page bodies."""

    def __init__(self, fetcher: Callable[..., Any]) -> None:
        self.fetcher = fetcher
        self.records: list[dict[str, Any]] = []

    async def __call__(self, url: str, *, budget: Any) -> Any:
        requested_host = urlsplit(url).hostname or "unknown"
        stage = "homepage" if not any(
            item["candidate_domain"] == requested_host and item["stage"] == "homepage"
            for item in self.records
        ) else "documentation"
        try:
            response = await self.fetcher(url, budget=budget)
        except Exception as exc:
            self.records.append({
                "candidate_domain": requested_host,
                "stage": stage,
                "fetch_status": "failed",
                "error_type": type(exc).__name__,
            })
            raise

        final_host = urlsplit(getattr(response, "final_url", "")).hostname
        record = {
            "candidate_domain": requested_host,
            "stage": stage,
            "fetch_status": "completed",
            "http_status": getattr(response, "status_code", None),
            "content_type": _safe_content_type(getattr(response, "headers", {})),
            "final_domain": final_host,
        }
        if stage == "homepage":
            record["redirect_safe"] = _homepage_redirect_is_safe(response)
            record["html_success"] = _is_html_success(response)
        else:
            record["redirect_safe"] = (
                isinstance(final_host, str)
                and final_host.casefold() == requested_host.casefold()
            )
            record["html_success"] = _is_html_success(response)
        self.records.append(record)
        return response


def _safe_content_type(headers: Any) -> str | None:
    if not isinstance(headers, dict):
        return None
    value = headers.get("content-type")
    if not isinstance(value, str):
        return None
    # Content type is metadata only; strip parameters and cap output.
    return value.split(";", 1)[0].strip().casefold()[:80]


def _candidate_diagnostics(
    sources: tuple[SearchSource, ...],
    fetch_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Summarize eligible candidate hosts without exposing paths or page content."""
    candidates = _candidate_home_urls(sources)
    diagnostics: list[dict[str, Any]] = []
    for candidate_url in candidates:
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
            # A fetched HTML documentation page can still fail the strict
            # brand/canonical/technical-content checks. Do not guess which.
            reason = "documentation_identity_or_technical_content_not_verified"

        diagnostics.append({
            "candidate_domain": host,
            "homepage": homepage,
            "documentation_fetch_count": len(docs),
            "documentation": docs,
            "rejection_reason": None if reason is None else reason,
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

    result: dict[str, Any] = {
        "search_status": "succeeded",
        "candidate_source_count": len(sources),
        "resolution_status": "needs_review",
        "resolution_reason": "no_search_sources",
        "identity": None,
        "candidate_diagnostics": [],
        "database_writes": 0,
        "queue_claims": 0,
    }
    if not sources:
        return result

    diagnostic_fetcher = _DiagnosticFetcher(fetcher)
    verifier = OfficialIdentityVerifier(
        searcher=_StaticSearch(sources),
        fetcher=diagnostic_fetcher,
    )
    identity = await verifier({"submitted_input": application_name.strip()})
    result["candidate_diagnostics"] = _candidate_diagnostics(
        sources, diagnostic_fetcher.records
    )
    result["excluded_candidate_source_count"] = max(
        0, len(sources) - len(result["candidate_diagnostics"])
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
