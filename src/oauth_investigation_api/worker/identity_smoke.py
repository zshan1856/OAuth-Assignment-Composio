"""Controlled live smoke test for the OpenAI identity-search adapter.

This command makes one bounded Responses API web-search request, then (when
sources are returned) runs the existing deterministic homepage/documentation
checks. It never writes to PostgreSQL, claims queue work, or publishes identity.
"""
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
)
from .safe_http import fetch_https_url


class _StaticSearch:
    """Reuse the already-completed live search without issuing a second request."""

    def __init__(self, sources: tuple[SearchSource, ...]) -> None:
        self.sources = sources

    async def search(self, _application_name: str) -> tuple[SearchSource, ...]:
        return self.sources


async def run_identity_smoke(
    application_name: str,
    *,
    searcher: Any,
    fetcher: Callable[..., Any] = fetch_https_url,
) -> dict[str, Any]:
    """Run one live search and deterministic verification without database writes."""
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
        "database_writes": 0,
        "queue_claims": 0,
    }
    if not sources:
        return result

    verifier = OfficialIdentityVerifier(
        searcher=_StaticSearch(sources),
        fetcher=fetcher,
    )
    identity = await verifier({"submitted_input": application_name.strip()})
    if identity is None:
        result["resolution_reason"] = "no_unique_official_identity_passed_checks"
        return result

    hostname = urlsplit(identity.website_url).hostname
    result.update(
        {
            "resolution_status": "verified",
            "resolution_reason": "official_homepage_and_linked_developer_docs_verified",
            "identity": {
                "canonical_name": identity.canonical_name,
                "canonical_domain": hostname,
                "website_url": identity.website_url,
                "developer_url": identity.developer_url,
                "evidence_count": len(identity.evidence),
            },
        }
    )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Run one live OpenAI web-search smoke test for Application Resolution. "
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
        print(
            json.dumps(
                {
                    "search_status": "not_run",
                    "error": "OPENAI_API_KEY is not configured.",
                }
            ),
            file=sys.stderr,
        )
        return 2

    try:
        result = asyncio.run(
            run_identity_smoke(args.application, searcher=searcher)
        )
    except OpenAIWebSearchError as exc:
        print(
            json.dumps(
                {
                    "search_status": "failed",
                    "error": str(exc),
                    "database_writes": 0,
                    "queue_claims": 0,
                }
            ),
            file=sys.stderr,
        )
        return 3
    except (OSError, TimeoutError, ValueError) as exc:
        print(
            json.dumps(
                {
                    "search_status": "failed",
                    "error": f"Smoke test could not complete: {type(exc).__name__}.",
                    "database_writes": 0,
                    "queue_claims": 0,
                }
            ),
            file=sys.stderr,
        )
        return 3

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
