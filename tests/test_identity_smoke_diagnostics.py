"""Tests for sanitized candidate-level identity smoke diagnostics."""
from __future__ import annotations

import unittest

from oauth_investigation_api.worker.identity_smoke import (
    _candidate_diagnostics,
    run_identity_smoke,
)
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

    async def test_supplied_official_homepage_is_fetched_with_name_and_optional_scenario(self):
        supplied_url = "https://diagnostic-app.example/company/home"
        fetched = []

        async def fetcher(url, *, budget):
            fetched.append(url)
            if url == supplied_url:
                return response(url, HOME)
            if url == "https://docs.diagnostic-app.example/oauth":
                return response(url, DOCS)
            raise AssertionError(f"Unexpected URL: {url}")

        result = await run_identity_smoke(
            "Diagnostic App",
            official_website_url=supplied_url,
            scenario_description="Connect our product to Diagnostic App.",
            searcher=Searcher(),
            fetcher=fetcher,
        )
        self.assertEqual(result["resolution_status"], "verified")
        self.assertIn(supplied_url, fetched)
        self.assertNotIn("https://diagnostic-app.example/", fetched)
        self.assertEqual(result["database_writes"], 0)
        self.assertEqual(result["queue_claims"], 0)

    async def test_diagnostic_uses_same_search_hint_link_priority_as_verifier(self):
        homepage = HOME.replace(
            '<body><a href="https://docs.diagnostic-app.example/oauth">',
            '<body>'
            '<a href="https://api.diagnostic-app.example/legacy">Developer documentation</a>'
            '<a href="https://api2.diagnostic-app.example/legacy">Developer documentation</a>'
            '<a href="https://api3.diagnostic-app.example/legacy">Developer documentation</a>'
            '<a href="https://docs.diagnostic-app.example/oauth">',
        )

        class SearcherWithDocumentationHint(Searcher):
            async def search(self, _name, *, search_intent=None):
                self.intents.append(search_intent)
                return (
                    SearchSource("https://diagnostic-app.example/", "Diagnostic App"),
                    SearchSource(
                        "https://docs.diagnostic-app.example/oauth",
                        "Diagnostic App API reference documentation",
                    ),
                )

        async def fetcher(url, *, budget):
            if url == "https://diagnostic-app.example/":
                return response(url, homepage)
            if url == "https://docs.diagnostic-app.example/oauth":
                return response(url, DOCS)
            if url.startswith("https://api"):
                return response(url, DOCS)
            raise AssertionError(f"Unexpected URL: {url}")

        result = await run_identity_smoke(
            "Diagnostic App",
            searcher=SearcherWithDocumentationHint(),
            fetcher=fetcher,
        )
        candidate = result["candidate_diagnostics"][0]
        accepted = next(
            item for item in candidate["documentation"]
            if item["accepted_by_verifier"]
        )
        self.assertEqual(result["resolution_status"], "verified")
        self.assertTrue(accepted["first_party_link_verified"])
        self.assertTrue(accepted["diagnostic_provenance_match"])
        self.assertTrue(accepted["documentation_identity_match"])
        self.assertEqual(
            accepted["documentation_rejection_reason"],
            None,
        )

    def test_verifier_acceptance_basis_is_separate_from_reconstructed_provenance(self):
        accepted_url = "https://developers.example/community"
        fingerprint = __import__("hashlib").sha256(
            accepted_url.encode("utf-8")
        ).hexdigest()
        record = {
            "candidate_domain": "diagnostic-app.example",
            "stage": "documentation",
            "final_url_fingerprint": fingerprint,
            "fetch_status": "completed",
            "html_success": True,
            "redirect_safe": True,
            "first_party_link_verified": False,
            "documentation_identity_match": False,
            "documentation_rejection_reason": "documentation_application_identity_mismatch",
        }

        homepage = {
            "candidate_domain": "diagnostic-app.example",
            "stage": "homepage",
            "fetch_status": "completed",
            "html_success": True,
            "redirect_safe": True,
            "homepage_rejection_reason": None,
        }
        diagnostics = _candidate_diagnostics(
            ["https://diagnostic-app.example/"],
            [homepage, record],
            "diagnostic-app.example",
            accepted_url,
            "first_party_linked_technical_documentation",
        )

        candidate = diagnostics[0]
        accepted = candidate["documentation"][0]
        self.assertEqual(candidate["verification_status"], "verified")
        self.assertIsNone(candidate["rejection_reason"])
        self.assertTrue(accepted["accepted_by_verifier"])
        self.assertEqual(
            accepted["acceptance_basis"],
            "first_party_linked_technical_documentation",
        )
        self.assertFalse(accepted["diagnostic_provenance_match"])
        self.assertFalse(accepted["diagnostic_identity_match"])
        # Preserve the independent diagnostic finding; do not disguise it.
        self.assertEqual(
            accepted["documentation_rejection_reason"],
            "documentation_application_identity_mismatch",
        )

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
        self.assertFalse(doc["redirect_safe"])

    async def test_documentation_identity_passes_but_missing_technical_content_is_diagnosed(self):
        nontechnical = """<!doctype html><html><head>
<title>Diagnostic App Developer Guide</title>
<meta property="og:site_name" content="Diagnostic App">
</head><body><h1>Developer documentation</h1><p>Welcome to the developer portal.</p></body></html>"""
        async def fetcher(url, *, budget):
            if url == "https://diagnostic-app.example/":
                return response(url, HOME)
            if url == "https://docs.diagnostic-app.example/oauth":
                return response(url, nontechnical)
            raise AssertionError("Unexpected URL")
        result = await run_identity_smoke(
            "Diagnostic App", searcher=Searcher(), fetcher=fetcher
        )
        doc = result["candidate_diagnostics"][0]["documentation"][0]
        self.assertTrue(doc["documentation_identity_match"])
        self.assertTrue(doc["documentation_context_match"])
        self.assertFalse(doc["technical_content_match"])
        self.assertEqual(doc["canonical_check_status"], "not_declared")
        self.assertEqual(
            doc["documentation_rejection_reason"],
            "documentation_technical_content_missing",
        )

    async def test_documentation_has_technical_content_but_wrong_application_identity(self):
        wrong_identity = DOCS.replace(
            "Diagnostic App", "Different Product"
        )
        async def fetcher(url, *, budget):
            if url == "https://diagnostic-app.example/":
                return response(url, HOME)
            if url == "https://docs.diagnostic-app.example/oauth":
                return response(url, wrong_identity)
            raise AssertionError("Unexpected URL")
        result = await run_identity_smoke(
            "Diagnostic App", searcher=Searcher(), fetcher=fetcher
        )
        doc = result["candidate_diagnostics"][0]["documentation"][0]
        self.assertFalse(doc["documentation_identity_match"])
        self.assertTrue(doc["documentation_context_match"])
        self.assertTrue(doc["technical_content_match"])
        self.assertEqual(
            doc["documentation_rejection_reason"],
            "documentation_application_identity_mismatch",
        )

    async def test_first_party_link_can_establish_docs_relationship_without_product_metadata(self):
        from oauth_investigation_api.worker.official_identity import (
            _developer_urls,
            _first_party_documentation_link_verified,
            _parse_html,
        )
        homepage = _parse_html(b"""<!doctype html><html><head>
<title>Diagnostic App</title>
<meta property="og:site_name" content="Diagnostic App">
</head><body><a href="https://docs.vendor.example/reference">API reference</a></body></html>""")
        self.assertIsNotNone(homepage)
        links = _developer_urls(
            "https://diagnostic-app.example/", homepage, "diagnostic-app.example"
        )
        self.assertEqual(len(links), 1)
        self.assertTrue(_first_party_documentation_link_verified(
            links[0], "https://docs.vendor.example/reference", "diagnostic-app.example"
        ))
        self.assertFalse(_first_party_documentation_link_verified(
            links[0], "https://attacker.example/reference", "diagnostic-app.example"
        ))
        homepage_html = HOME.replace(
            "https://docs.diagnostic-app.example/oauth",
            "https://docs.vendor.example/reference",
        )
        generic_docs = """<!doctype html><html><head>
<title>Developer Documentation</title>
<meta property="og:site_name" content="Vendor Developer Portal">
</head><body><h1>API reference</h1>
<p>OAuth access token endpoint and redirect URI configuration.</p></body></html>"""
        async def fetcher(url, *, budget):
            if url == "https://diagnostic-app.example/":
                return response(url, homepage_html)
            if url == "https://docs.vendor.example/reference":
                return response(url, generic_docs)
            raise AssertionError("Unexpected URL")
        result = await run_identity_smoke(
            "Diagnostic App", searcher=Searcher(), fetcher=fetcher
        )
        self.assertEqual(result["resolution_status"], "verified")
        doc = result["candidate_diagnostics"][0]["documentation"][0]
        self.assertFalse(doc["documentation_identity_match"])
        self.assertTrue(doc["first_party_link_verified"])
        self.assertTrue(doc["documentation_identity_accepted"])
        self.assertEqual(doc["documentation_identity_match_mode"], "first_party_link")
        self.assertTrue(doc["documentation_context_match"])
        self.assertTrue(doc["technical_content_match"])

    async def test_first_party_link_recognises_developer_hostname_with_generic_anchor(self):
        homepage_html = HOME.replace(
            "https://docs.diagnostic-app.example/oauth",
            "https://developers.vendor.example/start",
        ).replace(
            "Developer documentation</a>",
            "Open integration portal</a>",
        )
        generic_docs = """<!doctype html><html><head>
<title>Developer Documentation</title>
<meta property="og:site_name" content="Vendor Developer Portal">
</head><body><h1>Getting started</h1>
<p>OAuth access token endpoint and redirect URI configuration.</p></body></html>"""

        async def fetcher(url, *, budget):
            if url == "https://diagnostic-app.example/":
                return response(url, homepage_html)
            if url == "https://developers.vendor.example/start":
                return response(url, generic_docs)
            raise AssertionError("Unexpected URL")

        result = await run_identity_smoke(
            "Diagnostic App", searcher=Searcher(), fetcher=fetcher
        )
        self.assertEqual(result["resolution_status"], "verified")
        doc = result["candidate_diagnostics"][0]["documentation"][0]
        self.assertTrue(doc["first_party_link_verified"])
        self.assertTrue(doc["documentation_identity_accepted"])
        self.assertTrue(doc["first_party_source_url_valid"])
        self.assertTrue(doc["first_party_source_domain_match"])
        self.assertTrue(doc["first_party_target_url_valid"])
        self.assertTrue(doc["first_party_requested_url_match"])
        self.assertTrue(doc["first_party_documentation_hint_match"])
        self.assertFalse(doc["documentation_identity_match"])

    async def test_first_party_provenance_diagnostics_explain_nonmatching_target(self):
        from oauth_investigation_api.worker.official_identity import (
            FirstPartyDocumentationLink,
            _first_party_documentation_link_diagnostics,
        )
        link = FirstPartyDocumentationLink(
            url="https://developers.vendor.example/start",
            source_url="https://diagnostic-app.example/",
            anchor_text="Open integration portal",
        )
        checks = _first_party_documentation_link_diagnostics(
            link,
            "https://attacker.example/start",
            "diagnostic-app.example",
        )
        self.assertTrue(checks["first_party_source_url_valid"])
        self.assertTrue(checks["first_party_source_domain_match"])
        self.assertTrue(checks["first_party_target_url_valid"])
        self.assertFalse(checks["first_party_requested_url_match"])
        self.assertTrue(checks["first_party_documentation_hint_match"])

    async def test_first_party_link_does_not_bypass_technical_or_canonical_checks(self):
        homepage_html = HOME.replace(
            "https://docs.diagnostic-app.example/oauth",
            "https://docs.vendor.example/reference",
        )
        bad_docs = """<!doctype html><html><head>
<title>Developer Documentation</title>
<meta property="og:site_name" content="Vendor Developer Portal">
<link rel="canonical" href="https://attacker.example/reference">
</head><body><h1>API reference</h1><p>Welcome to our portal.</p></body></html>"""
        async def fetcher(url, *, budget):
            if url == "https://diagnostic-app.example/":
                return response(url, homepage_html)
            if url == "https://docs.vendor.example/reference":
                return response(url, bad_docs)
            raise AssertionError("Unexpected URL")
        result = await run_identity_smoke(
            "Diagnostic App", searcher=Searcher(), fetcher=fetcher
        )
        self.assertEqual(result["resolution_status"], "needs_review")
        doc = result["candidate_diagnostics"][0]["documentation"][0]
        self.assertTrue(doc["first_party_link_verified"])
        self.assertFalse(doc["technical_content_match"])
        self.assertEqual(doc["canonical_check_status"], "failed")

    async def test_first_party_link_rejects_explicit_conflicting_application_metadata(self):
        from oauth_investigation_api.worker.official_identity import (
            _developer_page_has_conflicting_identity,
            _parse_html,
        )
        page = _parse_html(b"""<!doctype html><html><head>
<title>Developer Documentation</title>
<meta property="og:site_name" content="Vendor Developer Portal">
<meta name="application-name" content="Different Product">
</head><body><h1>OAuth API reference</h1>
<p>Access token endpoint and redirect URI configuration.</p></body></html>""")
        self.assertIsNotNone(page)
        self.assertTrue(
            _developer_page_has_conflicting_identity(page, "Diagnostic App")
        )

    async def test_first_party_link_allows_generic_vendor_portal_identity(self):
        from oauth_investigation_api.worker.official_identity import (
            _developer_page_has_conflicting_identity,
            _parse_html,
        )
        page = _parse_html(b"""<!doctype html><html><head>
<title>Developer Documentation</title>
<meta property="og:site_name" content="Vendor Developer Portal">
</head><body><h1>OAuth API reference</h1>
<p>Access token endpoint and redirect URI configuration.</p></body></html>""")
        self.assertIsNotNone(page)
        self.assertFalse(
            _developer_page_has_conflicting_identity(page, "Diagnostic App")
        )

    async def test_api_reference_heading_alone_is_not_technical_content(self):
        from oauth_investigation_api.worker.official_identity import (
            _developer_documentation_diagnostics,
            _parse_html,
        )
        page = _parse_html(b"""<!doctype html><html><head>
<title>Developer Documentation</title></head><body>
<h1>API reference</h1><p>Welcome to our developer portal.</p>
</body></html>""")
        self.assertIsNotNone(page)
        checks = _developer_documentation_diagnostics(
            page, "https://docs.vendor.example/reference"
        )
        self.assertTrue(checks["documentation_context_match"])
        self.assertFalse(checks["technical_content_match"])

    async def test_documentation_identity_matches_connective_word_variation(self):
        from oauth_investigation_api.worker.official_identity import (
            _developer_page_matches,
            _parse_html,
        )
        page = _parse_html(b"""<html><head>
<title>WhatsApp Business Platform | Developers</title>
<meta property="og:site_name" content="WhatsApp Business Platform">
</head><body><h1>WhatsApp Business Platform API</h1></body></html>""")
        self.assertIsNotNone(page)
        self.assertTrue(_developer_page_matches(page, "WhatsApp for Business"))

    async def test_documentation_identity_diagnostics_identify_matching_metadata_field(self):
        from oauth_investigation_api.worker.official_identity import (
            _developer_page_identity_diagnostics,
            _parse_html,
        )
        page = _parse_html(b"""<html><head>
<title>Developer Documentation</title>
<meta property="og:site_name" content="WhatsApp Business Platform">
<meta name="application-name" content="WhatsApp Business Platform">
<script type="application/ld+json">{"@type":"SoftwareApplication","name":"WhatsApp Business Platform"}</script>
</head></html>""")
        self.assertIsNotNone(page)
        checks = _developer_page_identity_diagnostics(page, "WhatsApp for Business")
        self.assertTrue(checks["title_present"])
        self.assertFalse(checks["title_identity_match"])
        self.assertTrue(checks["site_name_present"])
        self.assertTrue(checks["site_name_identity_match"])
        self.assertTrue(checks["application_name_present"])
        self.assertTrue(checks["application_name_identity_match"])
        self.assertTrue(checks["jsonld_name_present"])
        self.assertTrue(checks["jsonld_identity_match"])

    async def test_documentation_identity_diagnostics_do_not_accept_unrelated_metadata(self):
        from oauth_investigation_api.worker.official_identity import (
            _developer_page_identity_diagnostics,
            _parse_html,
        )
        page = _parse_html(b"""<html><head>
<title>WhatsApp Consumer Developers</title>
<meta property="og:site_name" content="WhatsApp Consumer">
<meta name="application-name" content="Other Product">
<script type="application/ld+json">{"@type":"SoftwareApplication","name":"Other Product"}</script>
</head></html>""")
        self.assertIsNotNone(page)
        checks = _developer_page_identity_diagnostics(page, "WhatsApp for Business")
        self.assertTrue(checks["title_present"])
        self.assertFalse(checks["title_identity_match"])
        self.assertTrue(checks["site_name_present"])
        self.assertFalse(checks["site_name_identity_match"])
        self.assertTrue(checks["application_name_present"])
        self.assertFalse(checks["application_name_identity_match"])
        self.assertTrue(checks["jsonld_name_present"])
        self.assertFalse(checks["jsonld_identity_match"])

    async def test_documentation_identity_match_remains_ordered_and_product_specific(self):
        from oauth_investigation_api.worker.official_identity import (
            _developer_page_matches,
            _parse_html,
        )
        wrong_order = _parse_html(b"""<html><head>
<title>Business WhatsApp Platform Developers</title>
</head></html>""")
        unrelated_product = _parse_html(b"""<html><head>
<title>WhatsApp Consumer Developers</title>
<meta property="og:site_name" content="WhatsApp Consumer">
</head></html>""")
        self.assertIsNotNone(wrong_order)
        self.assertIsNotNone(unrelated_product)
        self.assertFalse(_developer_page_matches(wrong_order, "WhatsApp for Business"))
        self.assertFalse(_developer_page_matches(unrelated_product, "WhatsApp for Business"))

    async def test_documentation_identity_can_match_product_in_visible_heading(self):
        from oauth_investigation_api.worker.official_identity import (
            _developer_page_identity_diagnostics,
            _developer_page_matches,
            _parse_html,
        )
        page = _parse_html(b"""<!doctype html><html><head>
<title>Developer Documentation</title>
<meta property="og:site_name" content="Developer Portal">
</head><body>
<h1>WhatsApp Business Platform API</h1>
<h2>Cloud API reference</h2>
<p>OAuth authorization code and access token guidance.</p>
</body></html>""")
        self.assertIsNotNone(page)
        checks = _developer_page_identity_diagnostics(page, "WhatsApp for Business")
        self.assertTrue(checks["heading_present"])
        self.assertTrue(checks["heading_identity_match"])
        self.assertFalse(checks["title_identity_match"])
        self.assertFalse(checks["site_name_identity_match"])
        self.assertTrue(_developer_page_matches(page, "WhatsApp for Business"))

    async def test_documentation_identity_does_not_accept_body_only_or_unrelated_heading(self):
        from oauth_investigation_api.worker.official_identity import (
            _developer_page_identity_diagnostics,
            _developer_page_matches,
            _parse_html,
        )
        body_only = _parse_html(b"""<!doctype html><html><head>
<title>Developer Documentation</title>
<meta property="og:site_name" content="Developer Portal">
</head><body>
<h1>Getting Started</h1>
<p>Documentation for the WhatsApp Business Platform.</p>
</body></html>""")
        unrelated = _parse_html(b"""<!doctype html><html><head>
<title>Developer Documentation</title>
<meta property="og:site_name" content="Developer Portal">
</head><body>
<h1>WhatsApp Consumer API</h1>
<p>OAuth authorization code and access token guidance.</p>
</body></html>""")
        self.assertIsNotNone(body_only)
        self.assertIsNotNone(unrelated)
        body_checks = _developer_page_identity_diagnostics(
            body_only, "WhatsApp for Business"
        )
        unrelated_checks = _developer_page_identity_diagnostics(
            unrelated, "WhatsApp for Business"
        )
        self.assertFalse(body_checks["heading_identity_match"])
        self.assertFalse(unrelated_checks["heading_identity_match"])
        self.assertFalse(_developer_page_matches(body_only, "WhatsApp for Business"))
        self.assertFalse(_developer_page_matches(unrelated, "WhatsApp for Business"))

    async def test_reciprocal_link_is_reported_even_when_technical_check_fails(self):
        homepage = HOME.replace(
            "https://docs.diagnostic-app.example/oauth",
            "https://api.diagnostic-app.example/oauth",
        )
        migrated_nontechnical = """<!doctype html><html><head>
<title>Diagnostic App Developer Guide</title>
<meta property="og:site_name" content="Diagnostic App">
<link rel="canonical" href="https://docs.diagnostic-app.dev/oauth">
</head><body><h1>Developer documentation</h1>
<a href="https://diagnostic-app.example/">Diagnostic App</a>
</body></html>"""
        redirected = WorkerFetchResult(
            requested_url="https://api.diagnostic-app.example/oauth",
            final_url="https://docs.diagnostic-app.dev/oauth",
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=migrated_nontechnical.encode(),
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
        doc = result["candidate_diagnostics"][0]["documentation"][0]
        self.assertTrue(doc["documentation_identity_match"])
        self.assertEqual(doc["reciprocal_link_status"], "verified")
        self.assertEqual(doc["redirect_verification_status"], "verified")
        self.assertTrue(doc["redirect_safe"])
        self.assertFalse(doc["technical_content_match"])
        self.assertEqual(
            doc["documentation_rejection_reason"],
            "documentation_technical_content_missing",
        )
        self.assertEqual(result["resolution_status"], "needs_review")

    async def test_invalid_documentation_canonical_declaration_is_diagnosed(self):
        invalid_canonical = DOCS.replace(
            "https://docs.diagnostic-app.example/oauth",
            "https://unrelated.example/oauth",
        )
        async def fetcher(url, *, budget):
            if url == "https://diagnostic-app.example/":
                return response(url, HOME)
            if url == "https://docs.diagnostic-app.example/oauth":
                return response(url, invalid_canonical)
            raise AssertionError("Unexpected URL")
        result = await run_identity_smoke(
            "Diagnostic App", searcher=Searcher(), fetcher=fetcher
        )
        doc = result["candidate_diagnostics"][0]["documentation"][0]
        self.assertTrue(doc["documentation_identity_match"])
        self.assertEqual(doc["canonical_check_status"], "failed")
        self.assertEqual(
            doc["documentation_rejection_reason"],
            "documentation_canonical_declaration_invalid",
        )
        self.assertEqual(result["resolution_status"], "needs_review")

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

    async def test_product_mismatch_reports_each_high_signal_product_field(self):
        homepage = """<!doctype html><html><head>
<title>WhatsApp</title>
<meta property="og:site_name" content="WhatsApp">
<meta name="description" content="Business messaging tools">
<link rel="canonical" href="https://diagnostic-app.example/">
</head><body>
<h1>Connect with customers</h1>
<a href="https://docs.diagnostic-app.example/oauth">Developer documentation</a>
</body></html>"""
        async def fetcher(url, *, budget):
            return response(url, homepage)
        result = await run_identity_smoke(
            "WhatsApp Business Platform", searcher=Searcher(), fetcher=fetcher
        )
        candidate = result["candidate_diagnostics"][0]
        self.assertEqual(candidate["rejection_reason"], "homepage_brand_name_mismatch")
        checks = candidate["homepage"]["homepage_identity_diagnostics"]
        self.assertTrue(checks["brand_metadata_present"])
        self.assertFalse(checks["brand_metadata_conflict"])
        self.assertTrue(checks["brand_matches_submitted_name"])
        self.assertFalse(checks["exact_brand_name_match"])
        self.assertFalse(checks["product_phrase_in_title"])
        self.assertFalse(checks["product_phrase_in_description"])
        self.assertFalse(checks["product_phrase_in_headings"])
        self.assertFalse(checks["parent_brand_product_signal_match"])
        self.assertEqual(checks["product_identity_match_mode"], "no_match")
        self.assertEqual(checks["declared_brand_name_normalized"], "whatsapp")
        self.assertEqual(checks["declared_brand_source"], "og:site_name")
        self.assertEqual(checks["brand_name_match_reason"], "brand_name_matches_submitted_name")
        self.assertEqual(checks["product_phrase_match_reason"], "product_phrase_missing_from_title_description_and_headings")

    async def test_brand_mismatch_reports_normalized_value_source_and_reason(self):
        from oauth_investigation_api.worker.official_identity import (
            _homepage_product_match_diagnostics,
            _parse_html,
        )
        page = _parse_html(b"""<html><head>
<title>WhatsApp for Business</title>
<meta property="og:site_name" content="WhatsApp for Business">
<meta name="description" content="Business messaging tools">
</head><body><h1>WhatsApp Business Platform</h1></body></html>""")
        checks = _homepage_product_match_diagnostics(
            page,
            canonical_name="WhatsApp for Business",
            expected_name="WhatsApp Business Platform",
        )
        self.assertEqual(checks["declared_brand_name_normalized"], "whatsapp for business")
        self.assertEqual(checks["declared_brand_source"], "og:site_name")
        self.assertTrue(checks["brand_matches_submitted_name"])
        self.assertEqual(
            checks["brand_name_match_reason"],
            "brand_name_matches_submitted_name",
        )
        self.assertTrue(checks["product_phrase_in_headings"])
        self.assertTrue(checks["parent_brand_product_signal_match"])
        self.assertTrue(checks["product_identity_match"])
        self.assertEqual(
            checks["product_identity_match_mode"],
            "parent_brand_with_product_signal",
        )
        self.assertEqual(
            checks["product_phrase_match_reason"],
            "product_phrase_found_in_high_signal_field",
        )

    async def test_connective_word_in_declared_brand_does_not_block_exact_parent_brand_match(self):
        from oauth_investigation_api.worker.official_identity import (
            _homepage_product_match_diagnostics,
            _parse_html,
        )
        page = _parse_html(b"""<html><head>
<title>WhatsApp for Business</title>
<meta property="og:site_name" content="WhatsApp for Business">
</head><body><h1>WhatsApp Business Platform</h1></body></html>""")
        checks = _homepage_product_match_diagnostics(
            page,
            canonical_name="WhatsApp for Business",
            expected_name="WhatsApp Business Platform",
        )
        self.assertTrue(checks["brand_matches_submitted_name"])
        self.assertTrue(checks["product_phrase_in_headings"])
        self.assertTrue(checks["parent_brand_product_signal_match"])
        self.assertTrue(checks["product_identity_match"])
        self.assertEqual(checks["product_identity_match_mode"], "parent_brand_with_product_signal")

    async def test_brand_match_remains_exact_ordered_and_requires_full_product_signal(self):
        from oauth_investigation_api.worker.official_identity import (
            _contains_brand_name,
            _homepage_product_match_diagnostics,
            _parse_html,
        )
        self.assertFalse(_contains_brand_name("WhatsApp", "Business Platform"))
        self.assertFalse(_contains_brand_name("Business WhatsApp", "WhatsApp Business Platform"))
        self.assertFalse(_contains_brand_name("WhatsApp Consumer", "WhatsApp Business Platform"))
        page = _parse_html(b"""<html><head>
<title>WhatsApp for Business</title>
<meta property="og:site_name" content="WhatsApp for Business">
</head><body><p>WhatsApp Business Platform</p></body></html>""")
        checks = _homepage_product_match_diagnostics(
            page,
            canonical_name="WhatsApp for Business",
            expected_name="WhatsApp Business Platform",
        )
        self.assertTrue(checks["brand_matches_submitted_name"])
        self.assertFalse(checks["product_phrase_in_title"])
        self.assertFalse(checks["product_phrase_in_description"])
        self.assertFalse(checks["product_phrase_in_headings"])
        self.assertFalse(checks["product_identity_match"])

    async def test_parent_brand_with_product_phrase_in_description_is_diagnosed_as_match(self):
        from oauth_investigation_api.worker.official_identity import (
            _homepage_product_match_diagnostics,
            _parse_html,
        )
        page = _parse_html("""<!doctype html><html><head>
<title>WhatsApp</title>
<meta property="og:site_name" content="WhatsApp">
<meta name="description" content="WhatsApp Business Platform helps businesses connect">
</head><body></body></html>""".encode())
        self.assertIsNotNone(page)
        checks = _homepage_product_match_diagnostics(
            page,
            canonical_name="WhatsApp",
            expected_name="WhatsApp Business Platform",
        )
        self.assertTrue(checks["brand_matches_submitted_name"])
        self.assertTrue(checks["product_phrase_in_description"])
        self.assertTrue(checks["parent_brand_product_signal_match"])
        self.assertTrue(checks["product_identity_match"])
        self.assertEqual(
            checks["product_identity_match_mode"],
            "parent_brand_with_product_signal",
        )

    async def test_exact_brand_match_keeps_existing_match_semantics(self):
        from oauth_investigation_api.worker.official_identity import (
            _homepage_product_match_diagnostics,
            _parse_html,
        )
        page = _parse_html(b'<html><head><title>Diagnostic App</title></head></html>')
        checks = _homepage_product_match_diagnostics(
            page,
            canonical_name="Diagnostic App",
            expected_name="Diagnostic App",
        )
        self.assertTrue(checks["exact_brand_name_match"])
        self.assertTrue(checks["product_identity_match"])
        self.assertEqual(checks["product_identity_match_mode"], "exact_brand_match")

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


    async def test_candidate_status_requires_exact_accepted_documentation_fetch(self):
        from hashlib import sha256
        from oauth_investigation_api.worker.identity_smoke import _candidate_diagnostics

        accepted_url = "https://docs.diagnostic-app.example/oauth/reference"
        accepted_fingerprint = sha256(accepted_url.encode("utf-8")).hexdigest()
        homepage = {
            "candidate_domain": "diagnostic-app.example",
            "stage": "homepage",
            "fetch_status": "completed",
            "html_success": True,
            "redirect_safe": True,
            "homepage_rejection_reason": None,
        }
        rejected_doc = {
            "candidate_domain": "diagnostic-app.example",
            "stage": "documentation",
            "fetch_status": "completed",
            "html_success": True,
            "redirect_safe": False,
            "final_url_fingerprint": sha256(
                "https://business.facebook.com/rejected".encode("utf-8")
            ).hexdigest(),
            "documentation_rejection_reason": (
                "documentation_redirect_or_reciprocal_verification_failed"
            ),
        }
        accepted_doc = {
            "candidate_domain": "diagnostic-app.example",
            "stage": "documentation",
            "fetch_status": "completed",
            "html_success": True,
            "redirect_safe": True,
            "final_url_fingerprint": accepted_fingerprint,
            # The deterministic verifier selected this exact page after
            # following a developer portal's own documentation link. The
            # independent homepage-link diagnostic can still report mismatch.
            "documentation_rejection_reason": "documentation_application_identity_mismatch",
        }

        # A matching homepage domain alone must not erase documentation failure.
        rejected_only = _candidate_diagnostics(
            ["https://diagnostic-app.example/"],
            [homepage, rejected_doc],
            "diagnostic-app.example",
        )[0]
        self.assertEqual(rejected_only["verification_status"], "needs_review")
        self.assertEqual(
            rejected_only["rejection_reason"],
            "documentation_redirect_or_reciprocal_verification_failed",
        )
        self.assertFalse(rejected_only["accepted_documentation_fetch"])

        # A later successful fetch is explicitly identified, while earlier
        # rejected attempts remain visible as rejected attempts.
        with_accepted = _candidate_diagnostics(
            ["https://diagnostic-app.example/"],
            [homepage, rejected_doc, accepted_doc],
            "diagnostic-app.example",
            accepted_url,
        )[0]
        self.assertEqual(with_accepted["verification_status"], "verified")
        self.assertIsNone(with_accepted["rejection_reason"])
        self.assertTrue(with_accepted["accepted_documentation_fetch"])
        self.assertFalse(with_accepted["documentation"][0]["accepted_for_identity"])
        self.assertTrue(with_accepted["documentation"][1]["accepted_for_identity"])
        self.assertTrue(with_accepted["documentation"][1]["accepted_by_verifier"])
        self.assertEqual(
            with_accepted["documentation"][1]["acceptance_basis"],
            "exact_documentation_url_selected_by_deterministic_verifier",
        )
        self.assertEqual(
            with_accepted["documentation"][1]["documentation_rejection_reason"],
            "documentation_application_identity_mismatch",
        )
        self.assertEqual(
            with_accepted["documentation"][0]["documentation_rejection_reason"],
            "documentation_redirect_or_reciprocal_verification_failed",
        )

if __name__ == "__main__":
    unittest.main()
