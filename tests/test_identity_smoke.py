"""Tests for the controlled live identity-search smoke command."""
from __future__ import annotations

import unittest

from oauth_investigation_api.worker.identity_smoke import run_identity_smoke
from oauth_investigation_api.worker.official_identity import OpenAIWebSearchError, SearchSource
from oauth_investigation_api.worker.safe_http import WorkerFetchResult


HOME = """<!doctype html><html><head>
<title>Smoke Test App</title>
<meta property="og:site_name" content="Smoke Test App">
<link rel="canonical" href="https://smoke-test-app.example/">
</head><body>
<a href="/developers/oauth">Developer documentation</a>
</body></html>"""

DOCS = """<!doctype html><html><head>
<title>Smoke Test App Developer Documentation</title>
<meta property="og:site_name" content="Smoke Test App">
</head><body>OAuth configuration</body></html>"""


def page(url: str, content: str) -> WorkerFetchResult:
    return WorkerFetchResult(
        requested_url=url,
        final_url=url,
        status_code=200,
        headers={"content-type": "text/html; charset=utf-8"},
        body=content.encode("utf-8"),
        redirects_followed=0,
    )


class FakeSearcher:
    def __init__(self, sources):
        self.sources = tuple(sources)
        self.calls = []
        self.intents = []

    async def search(self, application_name, *, search_intent: str | None = None):
        self.calls.append(application_name)
        self.intents.append(search_intent)
        return self.sources


class FakeFetcher:
    def __init__(self):
        self.calls = []

    async def __call__(self, url, *, budget):
        self.calls.append(url)
        if url == "https://smoke-test-app.example/":
            return page(url, HOME)
        if url == "https://smoke-test-app.example/developers/oauth":
            return page(url, DOCS)
        raise AssertionError(f"Unexpected fetch URL: {url}")


class IdentitySmokeTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_search_sources_are_reused_for_one_deterministic_verification(self):
        searcher = FakeSearcher([
            SearchSource("https://smoke-test-app.example/", "Smoke Test App official site")
        ])
        fetcher = FakeFetcher()

        result = await run_identity_smoke(
            "Smoke Test App",
            searcher=searcher,
            fetcher=fetcher,
        )

        self.assertEqual(searcher.calls, ["Smoke Test App"] * 3)
        self.assertEqual(len(set(searcher.intents)), 3)
        self.assertEqual(result["successful_search_count"], 3)
        self.assertEqual(result["failed_search_count"], 0)
        self.assertEqual(result["search_status"], "succeeded")
        self.assertEqual(result["candidate_source_count"], 1)
        self.assertEqual(result["resolution_status"], "verified")
        self.assertEqual(
            result["identity"]["canonical_domain"],
            "smoke-test-app.example",
        )
        self.assertEqual(result["identity"]["evidence_count"], 2)
        self.assertEqual(result["database_writes"], 0)
        self.assertEqual(result["queue_claims"], 0)
        self.assertEqual(
            fetcher.calls,
            [
                "https://smoke-test-app.example/",
                "https://smoke-test-app.example/developers/oauth",
            ],
        )

    async def test_successful_search_without_sources_returns_review_without_fetch(self):
        searcher = FakeSearcher([])
        fetcher = FakeFetcher()

        result = await run_identity_smoke(
            "Unknown App",
            searcher=searcher,
            fetcher=fetcher,
        )

        self.assertEqual(result["search_status"], "succeeded")
        self.assertEqual(result["candidate_source_count"], 0)
        self.assertEqual(result["resolution_status"], "needs_review")
        self.assertEqual(result["resolution_reason"], "no_search_sources")
        self.assertEqual(fetcher.calls, [])
        self.assertEqual(result["database_writes"], 0)
        self.assertEqual(result["queue_claims"], 0)

    async def test_search_with_candidates_but_no_verified_pages_returns_review(self):
        searcher = FakeSearcher([
            SearchSource("https://smoke-test-app.example/", "Possible website")
        ])

        async def no_page_fetcher(url, *, budget):
            raise OSError("synthetic network failure")

        result = await run_identity_smoke(
            "Smoke Test App",
            searcher=searcher,
            fetcher=no_page_fetcher,
        )

        self.assertEqual(result["search_status"], "succeeded")
        self.assertEqual(result["resolution_status"], "needs_review")
        self.assertEqual(
            result["resolution_reason"],
            "no_unique_official_identity_passed_checks",
        )
        self.assertIsNone(result["identity"])

    async def test_invalid_searcher_result_is_rejected(self):
        class InvalidSearcher:
            async def search(self, _name, *, search_intent: str | None = None):
                return []

        with self.assertRaisesRegex(OpenAIWebSearchError, "invalid source collection"):
            await run_identity_smoke("Smoke Test App", searcher=InvalidSearcher())


if __name__ == "__main__":
    unittest.main()
