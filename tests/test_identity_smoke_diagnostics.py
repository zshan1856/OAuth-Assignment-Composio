"""Tests for sanitized candidate-level identity smoke diagnostics."""
from __future__ import annotations

import unittest

from oauth_investigation_api.worker.identity_smoke import run_identity_smoke
from oauth_investigation_api.worker.official_identity import SearchSource
from oauth_investigation_api.worker.safe_http import WorkerFetchResult


HOME = """<!doctype html><html><head>
<title>Diagnostic App</title>
<meta property="og:site_name" content="Diagnostic App">
<link rel="canonical" href="https://diagnostic-app.example/">
</head><body><a href="https://docs.diagnostic-app.example/oauth">
Developer documentation</a></body></html>"""

DOCS = """<!doctype html><html><head>
<title>Diagnostic App OAuth API Reference</title>
<meta property="og:site_name" content="Diagnostic App">
<link rel="canonical" href="https://docs.diagnostic-app.example/oauth">
</head><body>OAuth access token endpoint and redirect URI configuration.</body></html>"""


def response(url: str, body: str, status: int = 200) -> WorkerFetchResult:
    return WorkerFetchResult(
        requested_url=url,
        final_url=url,
        status_code=status,
        headers={"content-type": "text/html; charset=utf-8"},
        body=body.encode(),
        redirects_followed=0,
    )


class Searcher:
    def __init__(self):
        self.intents = []

    async def search(self, _name: str, *, search_intent: str | None = None):
        self.intents.append(search_intent)
        return (SearchSource("https://diagnostic-app.example/", "Diagnostic App"),)


class IdentitySmokeDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def test_successful_candidate_reports_homepage_and_external_docs_fetch(self):
        async def fetcher(url, *, budget):
            if url == "https://diagnostic-app.example/":
                return response(url, HOME)
            if url == "https://docs.diagnostic-app.example/oauth":
                return response(url, DOCS)
            raise AssertionError("Unexpected URL")

        searcher = Searcher()
        result = await run_identity_smoke("Diagnostic App", searcher=searcher, fetcher=fetcher)
        self.assertEqual(result["resolution_status"], "verified")
        self.assertEqual(len(searcher.intents), 3)
        self.assertEqual(len(set(searcher.intents)), 3)
        self.assertEqual(result["successful_search_count"], 3)
        self.assertEqual(result["failed_search_count"], 0)
        self.assertEqual(len(result["discovery_diagnostics"]), 3)
        self.assertEqual(
            result["discovery_diagnostics"][0]["candidate_domains"],
            ["diagnostic-app.example"],
        )
        self.assertNotIn("https://", str(result["discovery_diagnostics"]))
        self.assertNotIn("/oauth", str(result["discovery_diagnostics"]))
        self.assertEqual(result["database_writes"], 0)
        self.assertEqual(result["queue_claims"], 0)
        candidate = result["candidate_diagnostics"][0]
        self.assertEqual(candidate["candidate_domain"], "diagnostic-app.example")
        self.assertEqual(candidate["homepage"]["stage"], "homepage")
        self.assertEqual(candidate["documentation_fetch_count"], 1)
        self.assertEqual(candidate["documentation"][0]["stage"], "documentation")
        self.assertEqual(candidate["verification_status"], "verified")
        self.assertIsNone(candidate["rejection_reason"])
        self.assertNotIn("/oauth", str(candidate))
        self.assertNotIn("Diagnostic App OAuth", str(candidate))

    async def test_focused_search_failure_is_isolated_and_reported_without_urls(self):
        class PartiallyFailingSearcher(Searcher):
            async def search(self, name: str, *, search_intent: str | None = None):
                self.intents.append(search_intent)
                if search_intent and "OAuth" in search_intent:
                    raise OSError("sensitive provider response and URL must not leak")
                return (SearchSource("https://diagnostic-app.example/", "Diagnostic App"),)

        async def fetcher(url, *, budget):
            if url == "https://diagnostic-app.example/":
                return response(url, HOME)
            if url == "https://docs.diagnostic-app.example/oauth":
                return response(url, DOCS)
            raise AssertionError("Unexpected URL")

        searcher = PartiallyFailingSearcher()
        result = await run_identity_smoke(
            "Diagnostic App", searcher=searcher, fetcher=fetcher
        )
        self.assertEqual(len(searcher.intents), 3)
        self.assertEqual(result["search_status"], "partial")
        self.assertEqual(result["successful_search_count"], 2)
        self.assertEqual(result["failed_search_count"], 1)
        failed = [
            item for item in result["discovery_diagnostics"]
            if item["status"] == "failed"
        ]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["error_type"], "OSError")
        self.assertNotIn("sensitive", str(result))
        self.assertNotIn("https://", str(result["discovery_diagnostics"]))
        self.assertEqual(result["database_writes"], 0)
        self.assertEqual(result["queue_claims"], 0)

    async def test_cross_host_documentation_migration_reports_reciprocal_verification(self):
        homepage = HOME.replace(
            "https://docs.diagnostic-app.example/oauth",
            "https://api.diagnostic-app.example/oauth",
        )
        migrated_docs = DOCS.replace(
            "https://docs.diagnostic-app.example/oauth",
            "https://docs.diagnostic-app.dev/oauth",
        ).replace(
            "</body>",
            '<a href="https://diagnostic-app.example/">Diagnostic App</a></body>',
        )
        redirected = WorkerFetchResult(
            requested_url="https://api.diagnostic-app.example/oauth",
            final_url="https://docs.diagnostic-app.dev/oauth",
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=migrated_docs.encode(),
            redirects_followed=1,
        )

        async def fetcher(url, *, budget):
            if url == "https://diagnostic-app.example/":
                return response(url, homepage)
            if url == "https://api.diagnostic-app.example/oauth":
                return redirected
            raise AssertionError("Unexpected URL")

        result = await run_identity_smoke(
            "Diagnostic App", searcher=Searcher(), fetcher=fetcher
        )
        self.assertEqual(result["resolution_status"], "verified")
        doc = result["candidate_diagnostics"][0]["documentation"][0]
        self.assertTrue(doc["redirect_requires_reciprocal_verification"])
        self.assertEqual(doc["redirect_verification_status"], "verified")
        self.assertTrue(doc["redirect_safe"])

    async def test_cross_host_documentation_migration_without_reciprocal_link_stays_needs_review(self):
        homepage = HOME.replace(
            "https://docs.diagnostic-app.example/oauth",
            "https://api.diagnostic-app.example/oauth",
        )
        redirected = WorkerFetchResult(
            requested_url="https://api.diagnostic-app.example/oauth",
            final_url="https://attacker.example/oauth",
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=DOCS.encode(),
            redirects_followed=1,
        )

        async def fetcher(url, *, budget):
            if url == "https://diagnostic-app.example/":
                return response(url, homepage)
            if url == "https://api.diagnostic-app.example/oauth":
                return redirected
            raise AssertionError("Unexpected URL")

        result = await run_identity_smoke(
            "Diagnostic App", searcher=Searcher(), fetcher=fetcher
        )
        self.assertEqual(result["resolution_status"], "needs_review")
        doc = result["candidate_diagnostics"][0]["documentation"][0]
        self.assertTrue(doc["redirect_requires_reciprocal_verification"])
        self.assertEqual(doc["redirect_verification_status"], "not_verified")
        self.assertIsNone(doc["redirect_safe"])

    async def test_homepage_diagnostics_distinguish_rate_limit(self):
        async def fetcher(url, *, budget):
            return response(url, "", status=429)
        result = await run_identity_smoke("Diagnostic App", searcher=Searcher(), fetcher=fetcher)
        candidate = result["candidate_diagnostics"][0]
        self.assertEqual(candidate["rejection_reason"], "homepage_rate_limited")
        self.assertEqual(candidate["homepage"]["homepage_check_status"], "failed")

    async def test_homepage_diagnostics_distinguish_brand_mismatch(self):
        wrong_brand = HOME.replace("Diagnostic App", "Different Product")
        async def fetcher(url, *, budget):
            return response(url, wrong_brand)
        result = await run_identity_smoke("Diagnostic App", searcher=Searcher(), fetcher=fetcher)
        self.assertEqual(result["candidate_diagnostics"][0]["rejection_reason"], "homepage_brand_name_mismatch")

    async def test_homepage_diagnostics_distinguish_conflicting_brand_metadata(self):
        conflict = HOME.replace(
            '<meta property="og:site_name" content="Diagnostic App">',
            '<meta property="og:site_name" content="Diagnostic App">\n<meta name="application-name" content="Other Brand">',
        )
        async def fetcher(url, *, budget):
            return response(url, conflict)
        result = await run_identity_smoke("Diagnostic App", searcher=Searcher(), fetcher=fetcher)
        self.assertEqual(result["candidate_diagnostics"][0]["rejection_reason"], "homepage_brand_metadata_conflict")

    async def test_homepage_diagnostics_distinguish_missing_developer_link(self):
        no_link = HOME.replace(
            '<a href="https://docs.diagnostic-app.example/oauth">\nDeveloper documentation</a>',
            '<p>Welcome to Diagnostic App</p>',
        )
        async def fetcher(url, *, budget):
            return response(url, no_link)
        result = await run_identity_smoke("Diagnostic App", searcher=Searcher(), fetcher=fetcher)
        self.assertEqual(result["candidate_diagnostics"][0]["rejection_reason"], "homepage_developer_link_not_found")

    async def test_homepage_fetch_failure_has_sanitized_reason(self):
        async def fetcher(_url, *, budget):
            raise OSError("sensitive URL and response details must not be exposed")

        result = await run_identity_smoke("Diagnostic App", searcher=Searcher(), fetcher=fetcher)
        candidate = result["candidate_diagnostics"][0]
        self.assertEqual(candidate["rejection_reason"], "homepage_fetch_failed")
        self.assertEqual(candidate["homepage"]["error_type"], "OSError")
        self.assertNotIn("sensitive", str(result))
        self.assertNotIn("https://", str(result))
        self.assertEqual(result["database_writes"], 0)
        self.assertEqual(result["queue_claims"], 0)


if __name__ == "__main__":
    unittest.main()
