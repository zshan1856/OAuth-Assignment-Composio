"""Tests for conservative official-identity discovery and verification."""
from __future__ import annotations

import hashlib
import unittest

from oauth_investigation_api.worker.official_identity import (
    OfficialIdentityVerifier,
    OpenAIResponsesWebSearch,
    OpenAIWebSearchError,
    SearchSource,
    _extract_search_sources,
    _parse_html,
)
from oauth_investigation_api.worker.safe_http import WorkerFetchError, WorkerFetchResult


def html_response(url: str, body: str) -> WorkerFetchResult:
    encoded = body.encode("utf-8")
    return WorkerFetchResult(
        requested_url=url,
        final_url=url,
        status_code=200,
        headers={"content-type": "text/html; charset=utf-8"},
        body=encoded,
        redirects_followed=0,
    )


class FakeSearcher:
    def __init__(self, sources):
        self.sources = tuple(sources)
        self.queries = []
        self.intents = []

    async def search(self, application_name, *, search_intent=""):
        self.queries.append(application_name)
        self.intents.append(search_intent)
        return self.sources


class BlockedFetcher:
    """A site that refuses automated fetches (bot protection)."""

    async def __call__(self, url, *, budget):
        raise WorkerFetchError("http_status_blocked")


class FakeFetcher:
    def __init__(self, pages):
        self.pages = pages
        self.urls = []
        self.budgets = []

    async def __call__(self, url, *, budget):
        self.urls.append(url)
        self.budgets.append(budget)
        result = self.pages.get(url)
        if result is None:
            raise AssertionError(f"Unexpected URL fetch: {url}")
        return result


HOME = """<!doctype html>
<html>
<head>
  <title>Verified App</title>
  <meta property="og:site_name" content="Verified App">
  <link rel="canonical" href="https://verified-app.example/">
</head>
<body>
  <a href="/developers/oauth">Developer documentation</a>
</body>
</html>"""

DOCS = """<!doctype html>
<html>
<head>
  <title>Verified App Developer Documentation</title>
  <meta property="og:site_name" content="Verified App">
</head>
<body>OAuth setup instructions</body>
</html>"""


class SearchSourceExtractionTests(unittest.TestCase):
    def test_extracts_only_https_sources_from_web_search_call_items(self):
        payload = {
            "output": [
                {
                    "type": "web_search_call",
                    "action": {
                        "sources": [
                            {"url": "https://verified-app.example/", "title": "Verified App"},
                            {"url": "http://insecure.example/", "title": "Insecure"},
                            {"url": "https://user:pass@bad.example/", "title": "Credentials"},
                        ]
                    },
                },
                {
                    "type": "message",
                    "content": [{"text": "https://not-a-source.example/"}],
                },
            ]
        }
        sources = _extract_search_sources(payload)
        self.assertEqual(
            [(item.url, item.title) for item in sources],
            [("https://verified-app.example/", "Verified App")],
        )

    def test_ignores_missing_or_malformed_source_lists(self):
        self.assertEqual(_extract_search_sources({"output": [{"type": "web_search_call"}]}), ())
        self.assertEqual(_extract_search_sources(None), ())

    def test_html_parser_extracts_brand_canonical_and_developer_links(self):
        page = _parse_html(HOME.encode("utf-8"))
        self.assertIsNotNone(page)
        self.assertEqual(page.title, "Verified App")
        self.assertEqual(page.site_name, "Verified App")
        self.assertEqual(page.canonical_url, "https://verified-app.example/")
        self.assertEqual(page.developer_links, (("/developers/oauth", "Developer documentation"),))

    def test_words_containing_api_are_not_mistaken_for_developer_links(self):
        page = _parse_html(
            b'<html><head><title>Capital One</title></head>'
            b'<body><a href="/capital-one">Capital One</a></body></html>'
        )
        self.assertEqual(page.developer_links, ())

    def test_html_parser_extracts_product_name_from_json_ld(self):
        body = b"""<html><head><title>Verified App</title>
        <script type="application/ld+json">
        {"@type":"SoftwareApplication","name":"Verified App"}
        </script></head></html>"""
        page = _parse_html(body)
        self.assertEqual(page.jsonld_names, ("Verified App",))


class OpenAIResponsesWebSearchConfigurationTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_api_key_fails_with_a_sanitized_error(self):
        searcher = OpenAIResponsesWebSearch("")
        with self.assertRaisesRegex(OpenAIWebSearchError, "OPENAI_API_KEY is not configured"):
            await searcher.search("Slack")

    async def test_empty_application_query_is_rejected(self):
        searcher = OpenAIResponsesWebSearch("synthetic-test-key")
        with self.assertRaises(ValueError):
            await searcher.search("   ")


class OfficialIdentityVerifierTests(unittest.IsolatedAsyncioTestCase):
    async def test_requires_search_discovery_homepage_identity_and_linked_developer_docs(self):
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App official website")
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response("https://verified-app.example/", HOME),
            "https://verified-app.example/developers/oauth": html_response(
                "https://verified-app.example/developers/oauth", DOCS
            ),
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({
            "submitted_input": "Verified App",
            "submitted_url": None,
        })

        self.assertIsNotNone(result)
        self.assertEqual(result.canonical_name, "Verified App")
        self.assertEqual(result.website_url, "https://verified-app.example/")
        self.assertEqual(
            result.developer_url,
            "https://verified-app.example/developers/oauth",
        )
        self.assertEqual(
            [item["evidence_type"] for item in result.evidence],
            ["official_website", "official_developer_documentation"],
        )
        self.assertEqual(
            [item["verification_status"] for item in result.evidence],
            ["verified", "verified"],
        )
        self.assertTrue(all(item["source_authority"] == "official" for item in result.evidence))
        self.assertEqual(
            result.evidence[0]["content_hash"],
            hashlib.sha256(HOME.encode("utf-8")).hexdigest(),
        )
        self.assertEqual(searcher.queries, ["Verified App"] * 3)
        self.assertEqual(len(set(searcher.intents)), 3)
        self.assertEqual(len(fetcher.urls), 2)
        self.assertIs(fetcher.budgets[0], fetcher.budgets[1])

    async def test_officially_linked_parent_company_developer_docs_are_allowed(self):
        homepage = HOME.replace(
            'href="/developers/oauth"',
            'href="/developers/overview"',
        ).replace(
            "</body>",
            '<a href="https://developers.facebook.com/docs/whatsapp/cloud-api">Cloud API developer documentation</a></body>',
        )
        parent_docs = """<!doctype html><html><head>
        <title>Verified App OAuth API Reference</title>
        <meta property="og:site_name" content="Facebook for Developers">
        <meta name="description" content="Developer API documentation">
        </head><body><h1>Verified App API Reference</h1>
        <p>Use a bearer token in the authorization header. Configure access tokens and scopes.</p>
        </body></html>"""
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App official website"),
            SearchSource("https://developers.facebook.com/docs/whatsapp/cloud-api", "Verified App Cloud API"),
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response("https://verified-app.example/", homepage),
            "https://developers.facebook.com/docs/whatsapp/cloud-api": html_response(
                "https://developers.facebook.com/docs/whatsapp/cloud-api", parent_docs
            ),
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App"})
        self.assertIsNotNone(result)
        self.assertEqual(
            result.developer_url,
            "https://developers.facebook.com/docs/whatsapp/cloud-api",
        )

    async def test_product_label_can_match_verified_brand_only_with_product_specific_homepage_signal(self):
        homepage = HOME.replace(
            "<title>Verified App</title>",
            "<title>Verified App Business Platform</title>",
        ).replace(
            '<meta property="og:site_name" content="Verified App">',
            '<meta property="og:site_name" content="Verified App">',
        )
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App Business Platform"),
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response("https://verified-app.example/", homepage),
            "https://verified-app.example/developers/oauth": html_response(
                "https://verified-app.example/developers/oauth", DOCS
            ),
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App Business Platform"})
        self.assertIsNotNone(result)
        self.assertEqual(result.canonical_name, "Verified App")

    async def test_product_label_is_not_accepted_from_body_mention_alone(self):
        homepage = HOME.replace(
            "<title>Verified App</title>",
            "<title>Verified App</title>",
        ).replace(
            "</body>",
            "<p>Verified App Business Platform is one of our products.</p></body>",
        )
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App Business Platform"),
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response("https://verified-app.example/", homepage),
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App Business Platform"})
        self.assertIsNone(result)

    async def test_functional_subdomains_and_marketplace_results_are_not_homepage_candidates(self):
        from oauth_investigation_api.worker.official_identity import _candidate_home_urls

        sources = [
            SearchSource("https://faq.verified-app.example/", "Verified App FAQ"),
            SearchSource("https://external-docs.example/oauth", "Verified App OAuth API docs"),
            SearchSource("https://www.postman.com/verified-app", "Verified App Postman collection"),
            SearchSource("https://appexchange.salesforce.com/appxListingDetail?listingId=1", "Verified App AppExchange"),
            SearchSource("https://verified-app.example/", "Verified App official website"),
        ]
        self.assertEqual(
            _candidate_home_urls(sources, expected_name="Verified App"),
            ["https://verified-app.example/"],
        )

    async def test_user_submitted_url_without_search_corroboration_is_not_enough(self):
        searcher = FakeSearcher([])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", HOME
            )
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({
            "submitted_input": "Verified App",
            "submitted_url": "https://verified-app.example/",
        })

        self.assertIsNone(result)
        self.assertEqual(fetcher.urls, [])

    async def test_homepage_brand_must_match_submitted_application_name(self):
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App")
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", HOME
            )
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Different App"})
        self.assertIsNone(result)
        self.assertEqual(fetcher.urls, ["https://verified-app.example/"])

    async def test_shared_hosting_domain_cannot_become_canonical_identity(self):
        searcher = FakeSearcher([
            SearchSource("https://customer.github.io/", "Verified App")
        ])
        fetcher = FakeFetcher({})
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App"})
        self.assertIsNone(result)
        self.assertEqual(fetcher.urls, [])

    async def test_unlinked_external_documentation_is_not_considered(self):
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App"),
            SearchSource("https://external-docs.example/oauth", "Verified App OAuth API docs"),
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", HOME.replace(
                    'href="/developers/oauth"',
                    'href="/product/canvas"',
                )
            ),
            "https://verified-app.example/product/canvas": html_response(
                "https://verified-app.example/product/canvas",
                "<html><head><title>Verified App Canvas</title><meta property='og:site_name' content='Verified App'></head><body>Collaboration feature</body></html>",
            ),
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App"})
        self.assertIsNone(result)
        self.assertNotIn("https://external-docs.example/", fetcher.urls)

    async def test_www_to_apex_canonical_relationship_is_explicitly_supported(self):
        # The fetched host is www, while the page's canonical link remains apex.
        homepage = HOME
        searcher = FakeSearcher([
            SearchSource("https://www.verified-app.example/", "Verified App")
        ])
        fetcher = FakeFetcher({
            "https://www.verified-app.example/": html_response(
                "https://www.verified-app.example/", homepage
            ),
            "https://www.verified-app.example/developers/oauth": html_response(
                "https://www.verified-app.example/developers/oauth",
                DOCS.replace(
                    "https://verified-app.example/",
                    "https://www.verified-app.example/",
                ),
            ),
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App"})
        self.assertIsNotNone(result)
        self.assertEqual(result.website_url, "https://verified-app.example/")
        self.assertEqual(result.evidence[0]["observed_value"], "www.verified-app.example")
        self.assertEqual(result.evidence[0]["relationship"], "official_product_domain")
        self.assertEqual(result.evidence[1]["observed_value"], "verified-app.example")
        self.assertEqual(result.evidence[1]["relationship"], "official_canonical_host")

    async def test_homepage_cross_domain_redirect_is_rejected(self):
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App")
        ])
        redirected = WorkerFetchResult(
            requested_url="https://verified-app.example/",
            final_url="https://attacker.example/",
            status_code=200,
            headers={"content-type": "text/html"},
            body=HOME.encode("utf-8"),
            redirects_followed=1,
        )
        fetcher = FakeFetcher({"https://verified-app.example/": redirected})
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App"})
        self.assertIsNone(result)

    async def test_marketing_feature_page_with_api_language_is_not_developer_documentation(self):
        # Regression for the live Slack result: a feature/marketing page can
        # mention APIs and OAuth without being developer documentation.
        homepage = HOME.replace(
            'href="/developers/oauth"',
            'href="/intl/en-in/features/agentic-platform"',
        ).replace(
            "Developer documentation",
            "Developer platform",
        )
        marketing_page = """<!doctype html><html><head>
        <title>Verified App Agentic Platform</title>
        <meta property="og:site_name" content="Verified App">
        <meta name="description" content="Build agents with our platform and APIs.">
        </head><body><h1>Verified App Agentic Platform</h1>
        <p>Connect agents to business tools using our APIs and OAuth integrations.
        Explore product features and automate workflows.</p>
        </body></html>"""
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App official website")
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", homepage
            ),
            "https://verified-app.example/intl/en-in/features/agentic-platform": html_response(
                "https://verified-app.example/intl/en-in/features/agentic-platform",
                marketing_page,
            ),
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App"})
        self.assertIsNone(result)
        self.assertEqual(
            fetcher.urls,
            [
                "https://verified-app.example/",
                "https://verified-app.example/intl/en-in/features/agentic-platform",
            ],
        )

    async def test_feature_page_is_not_misclassified_as_developer_documentation(self):
        feature_page = """<!doctype html><html><head>
        <title>Verified App Canvas</title>
        <meta property="og:site_name" content="Verified App">
        </head><body><h1>Verified App Canvas</h1>
        <p>Create, share and collaborate on visual workspaces.</p>
        </body></html>"""
        homepage = HOME.replace(
            'href="/developers/oauth"',
            'href="/developers/canvas"',
        )
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App")
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", homepage
            ),
            "https://verified-app.example/developers/canvas": html_response(
                "https://verified-app.example/developers/canvas", feature_page
            ),
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App"})
        self.assertIsNone(result)

    async def test_officially_linked_external_developer_documentation_is_accepted(self):
        external_home = HOME.replace(
            'href="/developers/oauth"',
            'href="https://docs.example.dev/oauth/authorization"',
        )
        external_docs = """<!doctype html><html><head>
        <title>Verified App OAuth API Reference</title>
        <meta property="og:site_name" content="Verified App">
        <meta name="description" content="Developer documentation for OAuth API">
        <link rel="canonical" href="https://docs.example.dev/oauth/authorization">
        </head><body><h1>OAuth authorization</h1>
        <p>Exchange the authorization code at the token endpoint. Configure redirect URI and scopes.</p>
        </body></html>"""
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App")
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", external_home
            ),
            "https://docs.example.dev/oauth/authorization": html_response(
                "https://docs.example.dev/oauth/authorization", external_docs
            ),
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App"})
        self.assertIsNotNone(result)
        self.assertEqual(
            result.developer_url,
            "https://docs.example.dev/oauth/authorization",
        )
        self.assertEqual(
            result.evidence[1]["source_url"],
            "https://docs.example.dev/oauth/authorization",
        )
        self.assertEqual(
            result.evidence[1]["relationship"],
            "officially_linked_developer_documentation",
        )

    async def test_official_documentation_host_migration_requires_reciprocal_identity_link(self):
        homepage = HOME.replace(
            'href="/developers/oauth"',
            'href="https://api.verified-app.example/oauth"',
        )
        migrated_docs = """<!doctype html><html><head>
        <title>Verified App OAuth API Reference</title>
        <meta property="og:site_name" content="Verified App">
        <link rel="canonical" href="https://docs.verified-app.dev/oauth">
        </head><body>
        <h1>OAuth API Reference</h1>
        <p>Exchange the authorization code for an access token at the token endpoint.</p>
        <a href="https://verified-app.example/">Verified App</a>
        </body></html>"""
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App")
        ])
        redirected_docs = WorkerFetchResult(
            requested_url="https://api.verified-app.example/oauth",
            final_url="https://docs.verified-app.dev/oauth",
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=migrated_docs.encode("utf-8"),
            redirects_followed=1,
        )
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", homepage
            ),
            "https://api.verified-app.example/oauth": redirected_docs,
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App"})

        self.assertIsNotNone(result)
        self.assertEqual(
            result.developer_url,
            "https://docs.verified-app.dev/oauth",
        )
        self.assertEqual(
            result.evidence[1]["relationship"],
            "officially_linked_developer_documentation",
        )

    async def test_cross_domain_documentation_redirect_finds_reciprocal_link_after_long_navigation(self):
        homepage = HOME.replace(
            'href="/developers/oauth"',
            'href="https://api.verified-app.example/oauth"',
        )
        navigation = "".join(
            f'<a href="https://verified-app.example/resource-{index}">Resource {index}</a>'
            for index in range(125)
        )
        migrated_docs = """<!doctype html><html><head>
        <title>Verified App OAuth API Reference</title>
        <meta property="og:site_name" content="Verified App">
        <link rel="canonical" href="https://docs.verified-app.dev/oauth">
        </head><body>
        <h1>OAuth API Reference</h1>
        <p>Exchange the authorization code for an access token at the token endpoint.</p>
        """ + navigation + """
        <a href="https://verified-app.example/">Verified App</a>
        </body></html>"""
        redirected_docs = WorkerFetchResult(
            requested_url="https://api.verified-app.example/oauth",
            final_url="https://docs.verified-app.dev/oauth",
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=migrated_docs.encode("utf-8"),
            redirects_followed=1,
        )
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App")
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", homepage
            ),
            "https://api.verified-app.example/oauth": redirected_docs,
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App"})

        self.assertIsNotNone(result)
        self.assertEqual(result.developer_url, "https://docs.verified-app.dev/oauth")

    async def test_cross_host_docs_migration_to_parent_company_domain_requires_reciprocal_link(self):
        homepage = HOME.replace(
            'href="/developers/oauth"',
            'href="https://legacy-docs.example/oauth"',
        )
        migrated_docs = """<!doctype html><html><head>
        <title>Verified App OAuth API Reference</title>
        <meta property="og:site_name" content="Facebook for Developers">
        <link rel="canonical" href="https://developers.facebook.com/docs/verified-app/oauth">
        </head><body><h1>Verified App OAuth API Reference</h1>
        <p>Exchange the authorization code for an access token at the token endpoint.</p>
        <a href="https://verified-app.example/">Verified App</a>
        </body></html>"""
        redirected_docs = WorkerFetchResult(
            requested_url="https://legacy-docs.example/oauth",
            final_url="https://developers.facebook.com/docs/verified-app/oauth",
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=migrated_docs.encode("utf-8"),
            redirects_followed=1,
        )
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App official website"),
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", homepage
            ),
            "https://legacy-docs.example/oauth": redirected_docs,
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App"})
        self.assertIsNotNone(result)
        self.assertEqual(
            result.developer_url,
            "https://developers.facebook.com/docs/verified-app/oauth",
        )

    async def test_cross_domain_documentation_redirect_without_destination_canonical_is_rejected(self):
        homepage = HOME.replace(
            'href="/developers/oauth"',
            'href="https://api.verified-app.example/oauth"',
        )
        migrated_docs = """<!doctype html><html><head>
        <title>Verified App OAuth API Reference</title>
        <meta property="og:site_name" content="Verified App">
        </head><body>
        <h1>OAuth API Reference</h1>
        <p>Exchange the authorization code for an access token at the token endpoint.</p>
        <a href="https://verified-app.example/">Verified App</a>
        </body></html>"""
        redirected_docs = WorkerFetchResult(
            requested_url="https://api.verified-app.example/oauth",
            final_url="https://docs.verified-app.dev/oauth",
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=migrated_docs.encode("utf-8"),
            redirects_followed=1,
        )
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App")
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", homepage
            ),
            "https://api.verified-app.example/oauth": redirected_docs,
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App"})

        self.assertIsNone(result)

    async def test_cross_domain_documentation_redirect_without_reciprocal_link_is_rejected(self):
        homepage = HOME.replace(
            'href="/developers/oauth"',
            'href="https://api.verified-app.example/oauth"',
        )
        redirected_docs = WorkerFetchResult(
            requested_url="https://api.verified-app.example/oauth",
            final_url="https://attacker.example/oauth",
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=DOCS.replace(
                "Verified App Developer Documentation",
                "Verified App OAuth API Reference",
            ).replace(
                "OAuth setup instructions",
                "OAuth token endpoint and redirect URI configuration.",
            ).encode("utf-8"),
            redirects_followed=1,
        )
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App")
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", homepage
            ),
            "https://api.verified-app.example/oauth": redirected_docs,
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App"})

        self.assertIsNone(result)

    async def test_developer_documentation_cross_domain_redirect_is_rejected(self):
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App")
        ])
        redirected_docs = WorkerFetchResult(
            requested_url="https://verified-app.example/developers/oauth",
            final_url="https://attacker.example/oauth",
            status_code=200,
            headers={"content-type": "text/html"},
            body=DOCS.encode("utf-8"),
            redirects_followed=1,
        )
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", HOME
            ),
            "https://verified-app.example/developers/oauth": redirected_docs,
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App"})
        self.assertIsNone(result)

    async def test_non_root_submitted_url_is_not_reused_as_homepage(self):
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App")
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", HOME
            ),
            "https://verified-app.example/developers/oauth": html_response(
                "https://verified-app.example/developers/oauth", DOCS
            ),
        })
        initial_fetch = html_response(
            "https://verified-app.example/about",
            "<html><head><title>About</title></head></html>",
        )
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({
            "submitted_input": "Verified App",
            "fetch_result": initial_fetch,
        })
        self.assertIsNotNone(result)
        self.assertEqual(fetcher.urls[0], "https://verified-app.example/")

    async def test_multiple_verified_domains_are_ambiguous(self):
        other_home = HOME.replace(
            "verified-app.example", "verified-app-two.example"
        )
        other_docs = DOCS
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App"),
            SearchSource("https://verified-app-two.example/", "Verified App"),
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", HOME
            ),
            "https://verified-app.example/developers/oauth": html_response(
                "https://verified-app.example/developers/oauth", DOCS
            ),
            "https://verified-app-two.example/": html_response(
                "https://verified-app-two.example/", other_home
            ),
            "https://verified-app-two.example/developers/oauth": html_response(
                "https://verified-app-two.example/developers/oauth", other_docs
            ),
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "Verified App"})
        self.assertIsNone(result)

    async def test_reports_sanitized_search_and_candidate_diagnostics(self):
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App official website")
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response("https://verified-app.example/", HOME),
            "https://verified-app.example/developers/oauth": html_response(
                "https://verified-app.example/developers/oauth", DOCS
            ),
        })
        captured = {}
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({
            "submitted_input": "Verified App",
            "diagnostics_callback": captured.update,
        })

        self.assertIsNotNone(result)
        self.assertEqual(captured["diagnostic_version"], "identity.v1")
        self.assertEqual(captured["search_status"], "succeeded")
        self.assertEqual(captured["successful_search_count"], 3)
        self.assertEqual(captured["failed_search_count"], 0)
        self.assertEqual(captured["resolution_status"], "verified")
        self.assertEqual(
            captured["resolution_reason"],
            "official_homepage_and_linked_developer_docs_verified",
        )
        self.assertEqual(captured["candidate_diagnostics"][0]["verification_status"], "verified")
        self.assertIsNone(captured["candidate_diagnostics"][0]["rejection_reason"])
        self.assertNotIn("body", str(captured).lower())
        self.assertNotIn("api_key", str(captured).lower())

    async def test_reports_partial_search_failure_while_preserving_verified_identity(self):
        class PartiallyFailingSearcher:
            def __init__(self):
                self.calls = 0

            async def search(self, application_name, *, search_intent=""):
                self.calls += 1
                if self.calls == 2:
                    raise OpenAIWebSearchError("sensitive partial failure")
                return (SearchSource("https://verified-app.example/", "Verified App"),)

        captured = {}
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response("https://verified-app.example/", HOME),
            "https://verified-app.example/developers/oauth": html_response(
                "https://verified-app.example/developers/oauth", DOCS
            ),
        })
        verifier = OfficialIdentityVerifier(
            searcher=PartiallyFailingSearcher(),
            fetcher=fetcher,
        )
        result = await verifier({
            "submitted_input": "Verified App",
            "diagnostics_callback": captured.update,
        })

        self.assertIsNotNone(result)
        self.assertEqual(captured["search_status"], "partial")
        self.assertEqual(captured["successful_search_count"], 2)
        self.assertEqual(captured["failed_search_count"], 1)
        self.assertEqual(captured["resolution_status"], "verified")
        self.assertNotIn("sensitive partial failure", str(captured))

    async def test_distinguishes_total_search_failure_from_empty_search_results(self):
        class FailingSearcher:
            async def search(self, application_name, *, search_intent=""):
                raise OpenAIWebSearchError("sensitive provider response must not be persisted")

        captured = {}
        verifier = OfficialIdentityVerifier(
            searcher=FailingSearcher(),
            fetcher=BlockedFetcher(),
        )
        result = await verifier({
            "submitted_input": "Verified App",
            "diagnostics_callback": captured.update,
        })

        self.assertIsNone(result)
        self.assertEqual(captured["search_status"], "failed")
        self.assertEqual(captured["successful_search_count"], 0)
        self.assertEqual(captured["failed_search_count"], 3)
        self.assertEqual(captured["resolution_reason"], "no_eligible_homepage_candidates")
        self.assertNotIn("sensitive provider response", str(captured))


    async def test_url_input_is_searched_by_host_and_page_brand_is_used(self):
        searcher = FakeSearcher([
            SearchSource("https://verified-app.example/", "Verified App")
        ])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", HOME
            ),
            "https://verified-app.example/developers/oauth": html_response(
                "https://verified-app.example/developers/oauth", DOCS
            ),
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        result = await verifier({"submitted_input": "https://verified-app.example/"})
        self.assertIsNotNone(result)
        self.assertEqual(result.canonical_name, "Verified App")
        self.assertEqual(searcher.queries, ["verified-app.example"] * 3)
        self.assertEqual(len(set(searcher.intents)), 3)




class ExplicitHomepageCandidateTests(unittest.IsolatedAsyncioTestCase):
    async def test_verifies_supplied_homepage_even_when_search_omits_it(self):
        searcher = FakeSearcher([])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response(
                "https://verified-app.example/", HOME
            ),
            "https://verified-app.example/developers/oauth": html_response(
                "https://verified-app.example/developers/oauth", DOCS
            ),
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)

        identity = await verifier({
            "submitted_input": "Verified App",
            "submitted_url": "https://unrelated-search.example/",
            "verification_homepage_url": "https://verified-app.example/",
        })

        self.assertIsNotNone(identity)
        self.assertEqual(identity.website_url, "https://verified-app.example/")
        self.assertEqual(fetcher.urls[0], "https://verified-app.example/")
        self.assertEqual(searcher.queries, ["Verified App", "Verified App", "Verified App"])


if __name__ == "__main__":
    unittest.main()


BARE_HOME = """<!doctype html>
<html><head><title>Hugging Face - The AI community</title></head>
<body>Models, datasets and spaces.</body></html>"""


class UserSuppliedOfficialUrlFallbackTests(unittest.IsolatedAsyncioTestCase):
    """Prototype policy: trust the user's official URL when strict checks fail."""

    async def test_accepts_user_supplied_url_when_strict_checks_fail(self):
        searcher = FakeSearcher([])
        fetcher = FakeFetcher({
            "https://huggingface.co/": html_response("https://huggingface.co/", BARE_HOME)
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)
        captured = {}

        result = await verifier({
            "submitted_input": "Huggingface",
            "verification_homepage_url": "https://huggingface.co/",
            "diagnostics_callback": captured.update,
        })

        self.assertIsNotNone(result)
        self.assertEqual(result.canonical_name, "Huggingface")
        self.assertEqual(result.website_url, "https://huggingface.co/")
        # No search results or homepage docs links: the homepage is the docs root.
        self.assertEqual(result.developer_url, "https://huggingface.co/")
        self.assertEqual(len(result.evidence), 2)
        evidence = result.evidence[0]
        self.assertEqual(evidence["evidence_type"], "official_website")
        self.assertEqual(evidence["relationship"], "official_product_domain")
        self.assertEqual(evidence["observed_value"], "huggingface.co")
        self.assertIn("user-supplied official URL", evidence["notes"])
        self.assertEqual(captured["resolution_reason"], "user_supplied_official_url_accepted")

    async def test_fallback_resolves_through_identity_policy(self):
        from oauth_investigation_api.identity_resolution import resolve_official_domain
        from oauth_investigation_api.worker.application_resolution import (
            _identity_evidence_from_metadata,
        )
        fetcher = FakeFetcher({
            "https://huggingface.co/": html_response("https://huggingface.co/", BARE_HOME)
        })
        verifier = OfficialIdentityVerifier(searcher=FakeSearcher([]), fetcher=fetcher)
        result = await verifier({
            "submitted_input": "Huggingface",
            "verification_homepage_url": "https://huggingface.co/",
        })
        decision = resolve_official_domain(_identity_evidence_from_metadata(list(result.evidence)))
        self.assertEqual(decision.status, "resolved")
        self.assertEqual(decision.identity_key, "domain:v1:huggingface.co")

    async def test_follows_the_sites_own_redirect_to_its_home(self):
        # zoom.us -> www.zoom.com: where the official URL lands is the identity.
        redirected = WorkerFetchResult(
            requested_url="https://app.example/",
            final_url="https://www.other.example/",
            status_code=200,
            headers={"content-type": "text/html"},
            body=BARE_HOME.encode(),
            redirects_followed=1,
        )
        verifier = OfficialIdentityVerifier(
            searcher=FakeSearcher([]),
            fetcher=FakeFetcher({"https://app.example/": redirected}),
        )
        result = await verifier({
            "submitted_input": "App",
            "verification_homepage_url": "https://app.example/",
        })
        self.assertIsNotNone(result)
        self.assertEqual(result.website_url, "https://www.other.example/")

    async def test_redirect_to_shared_hosting_is_refused(self):
        redirected = WorkerFetchResult(
            requested_url="https://app.example/",
            final_url="https://customer.github.io/",
            status_code=200,
            headers={"content-type": "text/html"},
            body=BARE_HOME.encode(),
            redirects_followed=1,
        )
        verifier = OfficialIdentityVerifier(
            searcher=FakeSearcher([]),
            fetcher=FakeFetcher({"https://app.example/": redirected}),
        )
        result = await verifier({
            "submitted_input": "App",
            "verification_homepage_url": "https://app.example/",
        })
        self.assertIsNone(result)

    async def test_name_for_another_product_is_ignored_in_favour_of_the_url(self):
        zoom_home = BARE_HOME.replace("<head>", '<head><meta property="og:site_name" content="Zoom">', 1)
        redirected = WorkerFetchResult(
            requested_url="https://zoom.us/",
            final_url="https://www.zoom.com/",
            status_code=200,
            headers={"content-type": "text/html"},
            body=zoom_home.encode(),
            redirects_followed=1,
        )
        # Search by the typed name finds Slack; the URL still decides.
        verifier = OfficialIdentityVerifier(
            searcher=FakeSearcher([SearchSource("https://slack.com/", "Slack")]),
            fetcher=FakeFetcher({"https://zoom.us/": redirected, "https://slack.com/": html_response("https://slack.com/", BARE_HOME)}),
        )
        result = await verifier({
            "submitted_input": "Slack",
            "verification_homepage_url": "https://zoom.us/",
        })
        self.assertIsNotNone(result)
        self.assertEqual(result.website_url, "https://www.zoom.com/")
        self.assertEqual(result.canonical_name, "Zoom")

    async def test_rejects_shared_hosting_user_supplied_url(self):
        verifier = OfficialIdentityVerifier(
            searcher=FakeSearcher([]),
            fetcher=FakeFetcher({
                "https://customer.github.io/": html_response("https://customer.github.io/", BARE_HOME)
            }),
        )
        result = await verifier({
            "submitted_input": "Verified App",
            "verification_homepage_url": "https://customer.github.io/",
        })
        self.assertIsNone(result)

    async def test_rejects_non_html_or_failed_user_supplied_url(self):
        failed = WorkerFetchResult(
            requested_url="https://app.example/",
            final_url="https://app.example/",
            status_code=404,
            headers={"content-type": "text/html"},
            body=b"",
            redirects_followed=0,
        )
        verifier = OfficialIdentityVerifier(
            searcher=FakeSearcher([]),
            fetcher=FakeFetcher({"https://app.example/": failed}),
        )
        result = await verifier({
            "submitted_input": "App",
            "verification_homepage_url": "https://app.example/",
        })
        self.assertIsNone(result)

    async def test_blocked_homepage_is_accepted_when_search_confirms_the_domain(self):
        # attio.com refuses automated fetches; search still returns its own pages.
        verifier = OfficialIdentityVerifier(
            searcher=FakeSearcher([
                SearchSource("https://docs.attio.com/rest-api/how-to/authentication", "Authentication - Attio Docs"),
            ]),
            fetcher=BlockedFetcher(),
        )
        captured = {}
        result = await verifier({
            "submitted_input": "Attio",
            "verification_homepage_url": "https://attio.com/",
            "diagnostics_callback": captured.update,
        })
        self.assertIsNotNone(result)
        self.assertEqual(result.website_url, "https://attio.com/")
        self.assertEqual(result.canonical_name, "Attio")
        self.assertEqual(result.developer_url, "https://docs.attio.com/rest-api/how-to/authentication")
        self.assertIn("refused automated fetching", result.evidence[0]["notes"])
        self.assertEqual(captured["resolution_reason"], "user_supplied_official_url_accepted")

    async def test_blocked_homepage_without_search_confirmation_still_needs_review(self):
        verifier = OfficialIdentityVerifier(
            searcher=FakeSearcher([SearchSource("https://unrelated.example/attio", "Attio review")]),
            fetcher=BlockedFetcher(),
        )
        result = await verifier({
            "submitted_input": "Attio",
            "verification_homepage_url": "https://attio.com/",
        })
        self.assertIsNone(result)

    def test_edge_cleanup_keeps_closing_bracket(self):
        from oauth_investigation_api.worker.official_identity import clean_application_name
        self.assertEqual(clean_application_name("X (formerly Twitter)"), "X (formerly Twitter)")
        self.assertEqual(clean_application_name("  Zoom!  "), "Zoom")

    async def test_strict_verification_still_wins_when_it_succeeds(self):
        searcher = FakeSearcher([SearchSource("https://verified-app.example/", "Verified App")])
        fetcher = FakeFetcher({
            "https://verified-app.example/": html_response("https://verified-app.example/", HOME),
            "https://verified-app.example/developers/oauth": html_response(
                "https://verified-app.example/developers/oauth", DOCS
            ),
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)
        result = await verifier({
            "submitted_input": "Verified App",
            "verification_homepage_url": "https://verified-app.example/",
        })
        self.assertIsNotNone(result)
        self.assertEqual(result.developer_url, "https://verified-app.example/developers/oauth")


class UserSuppliedDocsRootTests(unittest.IsolatedAsyncioTestCase):
    async def test_picks_oauth_search_result_on_official_host_and_stage2_accepts_it(self):
        from oauth_investigation_api.worker.documentation_discovery import (
            _has_verified_developer_documentation_url,
        )
        searcher = FakeSearcher([
            SearchSource("https://github.com/huggingface/hub-docs", "Hub docs on GitHub"),
            SearchSource("https://huggingface.co/docs/hub/index", "Hub documentation"),
            SearchSource("https://huggingface.co/docs/hub/oauth", "Sign in with Hugging Face (OAuth)"),
        ])
        fetcher = FakeFetcher({
            "https://huggingface.co/": html_response("https://huggingface.co/", BARE_HOME),
            "https://huggingface.co/docs/hub/index": html_response(
                "https://huggingface.co/docs/hub/index", BARE_HOME
            ),
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)
        context = {
            "submitted_input": "Huggingface",
            "verification_homepage_url": "https://huggingface.co/",
        }
        result = await verifier(context)

        self.assertEqual(result.developer_url, "https://huggingface.co/docs/hub/oauth")
        metadata = {
            "identity_policy_version": "domain.v1",
            "identity_evidence": list(result.evidence),
        }
        self.assertTrue(_has_verified_developer_documentation_url(
            metadata, result.developer_url, "huggingface.co"
        ))

    async def test_falls_back_to_homepage_docs_link(self):
        home = """<!doctype html><html><head><title>Acme</title></head>
        <body><a href="/pricing">Pricing</a><a href="/docs">Documentation</a></body></html>"""
        verifier = OfficialIdentityVerifier(
            searcher=FakeSearcher([]),
            fetcher=FakeFetcher({"https://acme.example/": html_response("https://acme.example/", home)}),
        )
        result = await verifier({
            "submitted_input": "Acme",
            "verification_homepage_url": "https://acme.example/",
        })
        self.assertEqual(result.developer_url, "https://acme.example/docs")


class UserSuppliedDirectoryHostTests(unittest.IsolatedAsyncioTestCase):
    async def test_github_as_official_site_is_accepted_with_docs_subdomain(self):
        from oauth_investigation_api.worker.documentation_discovery import (
            _has_verified_developer_documentation_url,
        )
        searcher = FakeSearcher([
            SearchSource("https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps", "Authorizing OAuth apps - GitHub Docs"),
            SearchSource("https://someone.github.io/oauth-notes", "OAuth notes"),
        ])
        fetcher = FakeFetcher({
            "https://github.com/": html_response("https://github.com/", BARE_HOME),
        })
        verifier = OfficialIdentityVerifier(searcher=searcher, fetcher=fetcher)
        result = await verifier({
            "submitted_input": "Github",
            "verification_homepage_url": "https://github.com/",
        })
        self.assertIsNotNone(result)
        self.assertEqual(result.website_url, "https://github.com/")
        self.assertEqual(
            result.developer_url,
            "https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps",
        )
        metadata = {"identity_policy_version": "domain.v1", "identity_evidence": list(result.evidence)}
        self.assertTrue(_has_verified_developer_documentation_url(metadata, result.developer_url, "github.com"))
