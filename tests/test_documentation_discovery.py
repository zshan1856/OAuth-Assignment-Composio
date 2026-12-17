from __future__ import annotations

import unittest
from datetime import datetime, timezone
from uuid import uuid4

from oauth_investigation_api.worker.documentation_discovery import (
    MAX_DISCOVERED_LINKS,
    MAX_EXCERPT_CHARS,
    MAX_PARSED_ANCHORS,
    MAX_SOURCE_PAGES,
    DocumentationDiscoveryStage,
    _category_for,
    _discover_links,
    _normalise_candidate_url,
    _parse_documentation,
    _select_bounded_excerpt,
    remap_discovery_source_ids,
)
from oauth_investigation_api.worker.lease import WorkerLease
from oauth_investigation_api.worker.safe_http import (
    SourceFetchBudget,
    WorkerFetchError,
    WorkerFetchResult,
    _normalize_redirect_target,
)

ROOT = "https://developers.example.test/oauth"
HTML = b"""<!doctype html><html><head>
<title>Example Developer Documentation</title>
<link rel="canonical" href="https://developers.example.test/oauth">
</head><body>
<h1>Developer documentation</h1>
<a href="oauth/setup">OAuth setup</a>
<a href="/apps/register">Register an application</a>
<a href="/settings/permissions">Configure scopes and permissions</a>
<a href="/policies/app-review">App approval and verification</a>
<a href="https://other.example.test/oauth">External OAuth docs</a>
<a href="javascript:alert(1)">Unsafe</a>
</body></html>"""


def response(url: str, body: bytes = HTML, final_url: str | None = None) -> WorkerFetchResult:
    return WorkerFetchResult(
        requested_url=url,
        final_url=final_url or url,
        status_code=200,
        headers={"content-type": "text/html; charset=utf-8"},
        body=body,
        redirects_followed=0,
    )


class DocumentationDiscoveryParsingTests(unittest.TestCase):
    def test_parser_extracts_title_canonical_body_and_links(self):
        page = _parse_documentation(HTML)
        self.assertIsNotNone(page)
        self.assertEqual(page.title, "Example Developer Documentation")
        self.assertEqual(page.canonical_url, ROOT)
        self.assertIn(("oauth/setup", "OAuth setup"), page.links)
        self.assertIn("Developer documentation", page.body_text)

    def test_relevant_links_after_navigation_links_are_still_considered(self):
        navigation = "".join(
            f'<a href="/navigation/{index}">Home {index}</a>'
            for index in range(MAX_DISCOVERED_LINKS + 10)
        )
        html = (
            b'<html><head><title>Docs</title></head><body>'
            + navigation.encode()
            + b'<a href="oauth/setup">OAuth setup</a></body></html>'
        )
        page = _parse_documentation(html)
        self.assertLessEqual(len(page.links), MAX_PARSED_ANCHORS)
        links = _discover_links(
            page,
            "https://developers.example.test/reference/v2/",
            "developers.example.test",
        )
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0].url, "https://developers.example.test/reference/v2/oauth/setup")
        self.assertEqual(links[0].category, "oauth_setup")

    def test_parser_marks_truncated_page_even_when_selected_excerpt_is_shorter_than_limit(self):
        intro = "This page describes the product interface and account dashboard. " * 250
        body = (
            "<html><body>"
            + intro
            + "The provider requires the authorization code flow."
            + "</body></html>"
        ).encode()
        page = _parse_documentation(body)
        self.assertIsNotNone(page)
        self.assertTrue(page.body_truncated)
        self.assertLess(len(page.body_text), MAX_EXCERPT_CHARS)
        self.assertIn("authorization code flow", page.body_text)

    def test_bounded_excerpt_samples_oauth_requirements_beyond_page_prefix(self):
        intro = "This page describes the product interface and account dashboard in general terms. " * 100
        body = (
            intro
            + "The provider requires the authorization code flow. "
            + "Register the exact redirect URI in the developer console. "
            + "The client secret must be kept confidential."
        )
        excerpt = _select_bounded_excerpt(body)
        self.assertLessEqual(len(excerpt), MAX_EXCERPT_CHARS)
        self.assertIn("authorization code flow", excerpt)
        self.assertIn("redirect URI", excerpt)
        self.assertIn("client secret", excerpt)

    def test_document_categories_are_deterministic(self):
        self.assertEqual(_category_for("https://docs.example/oauth/setup"), "oauth_setup")
        self.assertEqual(_category_for("Register an application"), "application_registration")
        self.assertEqual(_category_for("Configure scopes and permissions"), "provider_configuration")
        self.assertEqual(_category_for("App review and verification"), "approval_and_verification")
        self.assertIsNone(_category_for("Product overview"))

    def test_only_https_links_on_the_verified_documentation_host_are_accepted(self):
        self.assertEqual(
            _normalise_candidate_url("/oauth/setup", ROOT, "developers.example.test"),
            "https://developers.example.test/oauth/setup",
        )
        self.assertIsNone(
            _normalise_candidate_url("https://other.example.test/oauth", ROOT, "developers.example.test")
        )
        self.assertIsNone(_normalise_candidate_url("javascript:alert(1)", ROOT, "developers.example.test"))
        self.assertIsNone(_normalise_candidate_url("http://developers.example.test/oauth", ROOT, "developers.example.test"))

    def test_redirect_host_allowlist_is_checked_before_next_hop(self):
        allowed = frozenset({"developers.example.test"})
        self.assertEqual(
            _normalize_redirect_target(
                ROOT,
                "/reference/v2",
                allowed,
            ),
            "https://developers.example.test/reference/v2",
        )
        with self.assertRaises(WorkerFetchError) as raised:
            _normalize_redirect_target(
                ROOT,
                "https://attacker.example.test/collect",
                allowed,
            )
        self.assertEqual(raised.exception.reason_code, "redirect_host_not_allowed")

    def test_link_discovery_prioritises_oauth_and_ignores_external_hosts(self):
        page = _parse_documentation(HTML)
        links = _discover_links(page, ROOT, "developers.example.test")
        self.assertEqual(
            [item.category for item in links],
            [
                "oauth_setup",
                "application_registration",
                "provider_configuration",
                "approval_and_verification",
            ],
        )
        self.assertTrue(all(item.relevance == "high" for item in links))
        self.assertFalse(any("other.example.test" in item.url for item in links))


class _FakeFetcher:
    def __init__(self):
        self.urls: list[str] = []
        self.budgets = []
        self.redirect_allowlists = []
        self.root_final_url = None

    async def __call__(self, url: str, *, budget, allowed_redirect_hosts=None):
        self.urls.append(url)
        self.budgets.append(budget)
        self.redirect_allowlists.append(allowed_redirect_hosts)
        final_url = self.root_final_url if len(self.urls) == 1 else None
        return response(url, final_url=final_url)



class DocumentationDiscoveryRedirectTests(unittest.IsolatedAsyncioTestCase):
    async def test_cross_host_redirect_is_rejected_as_untrusted_source(self):
        class RedirectFetcher:
            async def __call__(self, url, *, budget, allowed_redirect_hosts=None):
                return WorkerFetchResult(
                    requested_url=url,
                    final_url="https://attacker.example.test/oauth",
                    status_code=200,
                    headers={"content-type": "text/html"},
                    body=HTML,
                    redirects_followed=1,
                )

        stage = DocumentationDiscoveryStage(object(), fetcher=RedirectFetcher())
        source = await stage._retrieve(
            ROOT,
            category_hint="oauth_setup",
            relevance="high",
            discovery_method="verified_developer_documentation_link",
            budget=SourceFetchBudget(),
            trusted_host="developers.example.test",
        )
        self.assertEqual(source.retrieval_status, "failed")
        self.assertIsNone(source.content_hash)
        self.assertIsNone(source.excerpt)


class DocumentationSourceIdRemappingTests(unittest.TestCase):
    def test_persisted_source_ids_replace_temporary_ids_in_both_output_paths(self):
        output = {
            "sources": [
                {"url": "https://developers.example.test/oauth", "source_id": "temporary-1"}
            ],
            "agent_assessment": {
                "status": "completed",
                "proposal": {
                    "source_assessments": [
                        {"source_id": "temporary-1", "relevance": "high"}
                    ]
                },
            },
        }
        remap_discovery_source_ids(
            output,
            source_id_by_url={"https://developers.example.test/oauth": "persisted-uuid-1"},
            source_id_by_internal_id={"temporary-1": "persisted-uuid-1"},
        )
        self.assertEqual(output["sources"][0]["source_id"], "persisted-uuid-1")
        self.assertEqual(
            output["agent_assessment"]["proposal"]["source_assessments"][0]["source_id"],
            "persisted-uuid-1",
        )

    def test_unmapped_temporary_source_id_is_not_retained(self):
        output = {
            "sources": [{"url": "https://developers.example.test/missing"}],
            "agent_assessment": {"proposal": {"source_assessments": [{"source_id": "unknown"}]}},
        }
        remap_discovery_source_ids(
            output, source_id_by_url={}, source_id_by_internal_id={}
        )
        self.assertIsNone(output["sources"][0]["source_id"])
        self.assertIsNone(
            output["agent_assessment"]["proposal"]["source_assessments"][0]["source_id"]
        )


class DocumentationDiscoveryExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_stage_fetches_bounded_relevant_pages_and_returns_structured_output(self):
        lease = WorkerLease(
            run_id=uuid4(),
            investigation_id=uuid4(),
            run_number=1,
            execution_mode="initial",
            lease_generation=1,
            lease_expires_at=datetime.now(timezone.utc),
            lease_capability="a" * 64,
        )
        fetcher = _FakeFetcher()
        fetcher.root_final_url = "https://developers.example.test/reference/v2/"
        agent_calls = []

        async def agent_client(agent_name, context):
            agent_calls.append((agent_name, context))
            return {
                "contract_version": "agent.output.v1",
                "agent_name": "documentation_discovery",
                "status": "completed",
                "result": {
                    "source_assessments": [
                        {
                            "source_id": item["source_id"],
                            "relevance": "high",
                            "reason": "OAuth-related official documentation",
                        }
                        for item in context["sources"]
                    ],
                    "coverage_gaps": ["approval_and_verification"],
                    "research_questions": ["Is app review required?"],
                },
                "limitations": [],
                "review_questions": [],
            }

        stage = DocumentationDiscoveryStage(
            object(), fetcher=fetcher, agent_client=agent_client
        )
        snapshot = {
            "application_id": uuid4(),
            "canonical_name": "Example",
            "canonical_domain": "example.test",
            "developer_url": ROOT,
            "developer_url_verified": True,
            "investigation_id": lease.investigation_id,
            "execution_mode": "initial",
            "trace_id": uuid4(),
        }
        stage._begin_stage = lambda _lease: (
            snapshot, uuid4(), 1, datetime.now(timezone.utc), uuid4(), None
        )
        persisted = {}
        stage._persist_result = lambda *args, **kwargs: persisted.update(
            {"sources": args[6], "output": args[7], "blocked": kwargs["blocked"]}
        )

        result = await stage.execute(lease)

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.source_count, 5)
        # The fixture pages are short, so the sibling docs hosts are probed too
        # (they fail here and add no sources); everything else stays on the root host.
        probes = {"https://docs.example.test/", "https://developer.example.test/"}
        core = [(url, allow) for url, allow in zip(fetcher.urls, fetcher.redirect_allowlists) if url not in probes]
        self.assertEqual(set(fetcher.urls) - {url for url, _ in core}, probes)
        self.assertEqual(len(core), min(MAX_SOURCE_PAGES, 5))
        self.assertEqual(len({id(item) for item in fetcher.budgets}), 1)
        self.assertEqual(core[1][0], "https://developers.example.test/reference/v2/oauth/setup")
        self.assertTrue(all(allow == frozenset({"developers.example.test"}) for _, allow in core))
        self.assertEqual(persisted["blocked"], False)
        self.assertEqual(persisted["output"]["contract_version"], "documentation_discovery.output.v1")
        self.assertEqual(len(agent_calls), 1)
        self.assertEqual(agent_calls[0][0], "documentation_discovery")
        self.assertEqual(
            persisted["output"]["agent_assessment"]["status"], "completed"
        )
        self.assertEqual(
            persisted["output"]["agent_assessment"]["proposal"]["coverage_gaps"],
            ["approval_and_verification"],
        )
        self.assertEqual(persisted["output"]["coverage"]["oauth_setup"], "found")
        self.assertEqual(persisted["output"]["coverage"]["application_registration"], "found")
        self.assertEqual(persisted["output"]["coverage"]["provider_configuration"], "found")
        self.assertEqual(persisted["output"]["coverage"]["approval_and_verification"], "found")
        self.assertTrue(all(item["authority"] == "official" for item in persisted["output"]["sources"]))

    async def _run_homepage_fallback(self, developer_url, developer_url_verified):
        lease = WorkerLease(
            run_id=uuid4(),
            investigation_id=uuid4(),
            run_number=1,
            execution_mode="initial",
            lease_generation=1,
            lease_expires_at=datetime.now(timezone.utc),
            lease_capability="c" * 64,
        )
        fetched = []

        async def fail(url, *, budget, allowed_redirect_hosts=None):
            from oauth_investigation_api.worker.safe_http import WorkerFetchError
            fetched.append(url)
            raise WorkerFetchError("dns_no_addresses")

        stage = DocumentationDiscoveryStage(object(), fetcher=fail)
        snapshot = {
            "application_id": uuid4(),
            "canonical_name": "Example",
            "canonical_domain": "example.test",
            "developer_url": developer_url,
            "developer_url_verified": developer_url_verified,
            "investigation_id": lease.investigation_id,
            "execution_mode": "initial",
            "trace_id": uuid4(),
        }
        stage._begin_stage = lambda _lease: (
            snapshot, uuid4(), 1, datetime.now(timezone.utc), uuid4(), None
        )
        persisted = {}
        stage._persist_result = lambda *args, **kwargs: persisted.update(
            {"sources": args[6], "output": args[7], "blocked": kwargs["blocked"]}
        )
        result = await stage.execute(lease)
        return result, fetched, persisted

    async def test_missing_developer_url_starts_from_official_homepage(self):
        result, fetched, persisted = await self._run_homepage_fallback(None, False)
        self.assertEqual(fetched[0], "https://example.test/")
        self.assertEqual(result.status, "completed")
        self.assertFalse(persisted["blocked"])
        self.assertEqual(persisted["sources"][0].discovery_method, "official_homepage_fallback")

    async def test_unverified_developer_url_is_not_fetched_homepage_is_used(self):
        result, fetched, persisted = await self._run_homepage_fallback(ROOT, False)
        self.assertNotIn(ROOT, fetched)
        self.assertEqual(fetched[0], "https://example.test/")
        self.assertEqual(result.status, "completed")

    async def test_transport_failure_is_recorded_as_partial_discovery(self):
        lease = WorkerLease(
            run_id=uuid4(),
            investigation_id=uuid4(),
            run_number=1,
            execution_mode="initial",
            lease_generation=1,
            lease_expires_at=datetime.now(timezone.utc),
            lease_capability="b" * 64,
        )

        async def fail(_url, *, budget, allowed_redirect_hosts=None):
            from oauth_investigation_api.worker.safe_http import WorkerFetchError
            raise WorkerFetchError("dns_no_addresses")

        stage = DocumentationDiscoveryStage(object(), fetcher=fail)
        snapshot = {
            "application_id": uuid4(),
            "canonical_name": "Example",
            "canonical_domain": "example.test",
            "developer_url": ROOT,
            "developer_url_verified": True,
            "investigation_id": lease.investigation_id,
            "execution_mode": "initial",
            "trace_id": uuid4(),
        }
        stage._begin_stage = lambda _lease: (
            snapshot, uuid4(), 1, datetime.now(timezone.utc), uuid4(), None
        )
        persisted = {}
        stage._persist_result = lambda *args, **kwargs: persisted.update(
            {"sources": args[6], "output": args[7]}
        )

        result = await stage.execute(lease)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.discovery_status, "partial")
        self.assertEqual(result.source_count, 1)
        self.assertEqual(persisted["sources"][0].retrieval_status, "inaccessible")
        self.assertIn("could not be fully retrieved", persisted["output"]["limitations"][0])


if __name__ == "__main__":
    unittest.main()


class DocumentationResearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_targeted_research_fetches_official_pages_metadata_and_acts_on_assessment(self):
        from types import SimpleNamespace
        from oauth_investigation_api.worker.documentation_discovery import (
            RESEARCH_INTENTS, _is_unhelpful_url,
        )

        lease = WorkerLease(
            run_id=uuid4(), investigation_id=uuid4(), run_number=1,
            execution_mode="initial", lease_generation=1,
            lease_expires_at=datetime.now(timezone.utc), lease_capability="a" * 64,
        )
        fetched: list[str] = []
        page_counter = iter(range(1000))

        async def fetcher(url, *, budget, allowed_redirect_hosts=None):
            fetched.append(url)
            if url.endswith("/.well-known/openid-configuration") and "developers" not in url:
                return WorkerFetchResult(
                    requested_url=url, final_url=url, status_code=200,
                    headers={"content-type": "application/json"},
                    body=b'{"issuer":"https://example.test","authorization_endpoint":"https://example.test/oauth/authorize"}',
                    redirects_followed=0,
                )
            if "/.well-known/" in url:
                return WorkerFetchResult(
                    requested_url=url, final_url=url, status_code=404,
                    headers={"content-type": "text/html"}, body=b"", redirects_followed=0,
                )
            unique = f"<p>Unique page {next(page_counter)}.</p>".encode()
            return response(url, body=HTML.replace(b"</body>", unique + b"</body>"))

        searches: list[str] = []

        class Searcher:
            async def search(self, name, *, search_intent):
                searches.append(search_intent)
                return (
                    SimpleNamespace(url="https://docs.example.test/apps/creating-an-oauth-app", title="Creating an OAuth app"),
                    SimpleNamespace(url="https://evil.test/oauth", title="Not official"),
                    SimpleNamespace(url="https://example.test/oauth/authorize?client_id={id}", title="Authorize"),
                    SimpleNamespace(url="https://example.test/blog/oauth-news", title="Blog"),
                    SimpleNamespace(url="https://example.test/docs/app-review", title="App review"),
                )

        async def agent_client(agent_name, context):
            return {
                "contract_version": "agent.output.v1",
                "agent_name": "documentation_discovery",
                "status": "completed",
                "result": {
                    "source_assessments": [
                        {
                            "source_id": item["source_id"],
                            "relevance": "not_relevant" if "permissions" in item["url"] else "high",
                            "reason": "assessment",
                        }
                        for item in context["sources"]
                    ],
                    "coverage_gaps": ["approval_and_verification"],
                    "research_questions": ["How long does app review take?"],
                },
                "limitations": [],
                "review_questions": [],
            }

        stage = DocumentationDiscoveryStage(
            object(), fetcher=fetcher, agent_client=agent_client, searcher=Searcher()
        )
        snapshot = {
            "application_id": uuid4(), "canonical_name": "Example",
            "canonical_domain": "example.test", "developer_url": ROOT,
            "developer_url_verified": True, "investigation_id": lease.investigation_id,
            "execution_mode": "initial", "trace_id": uuid4(),
        }
        stage._begin_stage = lambda _lease: (
            snapshot, uuid4(), 1, datetime.now(timezone.utc), uuid4(), None
        )
        persisted = {}
        stage._persist_result = lambda *args, **kwargs: persisted.update(
            {"sources": args[6], "output": args[7]}
        )

        result = await stage.execute(lease)

        self.assertEqual(result.status, "completed")
        self.assertEqual(searches[: len(RESEARCH_INTENTS)], list(RESEARCH_INTENTS))
        self.assertIn("How long does app review take?", searches)
        self.assertIn("https://docs.example.test/apps/creating-an-oauth-app", fetched)
        self.assertIn("https://example.test/docs/app-review", fetched)
        self.assertFalse(any("evil.test" in url or "blog" in url or "client_id" in url for url in fetched))
        urls = [item.url for item in persisted["sources"]]
        self.assertIn("https://example.test/.well-known/openid-configuration", urls)
        metadata = next(item for item in persisted["sources"] if "well-known" in item.url)
        self.assertEqual(metadata.retrieval_status, "retrieved")
        self.assertIn("authorization_endpoint", metadata.excerpt)
        self.assertFalse(any("permissions" in url for url in urls))
        self.assertTrue(persisted["output"]["research"]["searches_enabled"])
        self.assertTrue(any("not relevant" in note for note in persisted["output"]["research"]["notes"]))
        self.assertTrue(_is_unhelpful_url("https://docs.github.com/api/article/body?pathname=/en/apps"))
        self.assertFalse(_is_unhelpful_url("https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/creating-an-oauth-app"))

    def test_excerpt_does_not_split_domains_into_fragments(self):
        text = ("Filler sentence about the dashboard. " * 400) + (
            "Starting soon, GitHub.com will reject authorization requests that use a redirect URL containing a fragment."
        )
        excerpt = _select_bounded_excerpt(text)
        self.assertIn("GitHub.com will reject authorization requests", excerpt)


class DocsSubdomainProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_landing_page_falls_through_to_docs_subdomain(self):
        from oauth_investigation_api.worker.documentation_discovery import (
            SourceFetchBudget, _RetrievedSource,
        )
        long_text = ("OAuth 2.0 authorization code flow with PKCE. Scopes tweet.read and users.read. " * 20)
        docs_html = (
            "<html><head><title>X API docs</title></head><body><p>" + long_text
            + '</p><a href="/fundamentals/authentication/oauth-2-0/authorization-code">OAuth 2.0</a></body></html>'
        ).encode()
        fetched: list[str] = []

        async def fetcher(url, *, budget, allowed_redirect_hosts=None):
            fetched.append(url)
            if url.startswith("https://docs.x.com/"):
                return response(url, body=docs_html)
            raise WorkerFetchError("http_status_blocked")

        stage = DocumentationDiscoveryStage(object(), fetcher=fetcher)
        shell = _RetrievedSource(
            source_id=uuid4(), url="https://developer.x.com/", title="X Developer Platform",
            category="developer_overview", relevance="high", retrieval_status="retrieved",
            http_status=200, content_type="text/html", canonical_url=None, retrieved_at=None,
            content_hash="a", excerpt="X Developer Platform", discovery_method="test",
        )
        sources = [shell]
        notes: list[str] = []
        await stage._probe_docs_subdomains(
            {"canonical_domain": "x.com"}, sources, SourceFetchBudget(), "developer.x.com", notes,
        )
        urls = [item.url for item in sources]
        self.assertIn("https://docs.x.com/", urls)
        self.assertIn("https://docs.x.com/fundamentals/authentication/oauth-2-0/authorization-code", urls)
        self.assertNotIn("https://developer.x.com/", fetched)  # the starting host is not re-fetched
        self.assertTrue(any("docs.x.com" in note for note in notes))

    async def test_substantial_pages_skip_the_probe(self):
        from oauth_investigation_api.worker.documentation_discovery import (
            SourceFetchBudget, _RetrievedSource,
        )
        fetched: list[str] = []

        async def fetcher(url, *, budget, allowed_redirect_hosts=None):
            fetched.append(url)
            raise WorkerFetchError("unexpected")

        stage = DocumentationDiscoveryStage(object(), fetcher=fetcher)
        sources = [
            _RetrievedSource(
                source_id=uuid4(), url=f"https://example.test/docs/{i}", title="Docs",
                category="oauth_setup", relevance="high", retrieval_status="retrieved",
                http_status=200, content_type="text/html", canonical_url=None, retrieved_at=None,
                content_hash=str(i), excerpt="x" * 2000, discovery_method="test",
            )
            for i in range(2)
        ]
        await stage._probe_docs_subdomains(
            {"canonical_domain": "example.test"}, sources, SourceFetchBudget(), "example.test", [],
        )
        self.assertEqual(fetched, [])


class ScenarioAndLlmsTxtTests(unittest.IsolatedAsyncioTestCase):
    def test_scenario_adds_one_use_case_search(self):
        from oauth_investigation_api.worker.documentation_discovery import (
            RESEARCH_INTENTS, _research_intents, _scenario_description,
        )
        self.assertEqual(_research_intents({}), RESEARCH_INTENTS)
        description = _scenario_description({"description": "  Let creators upload\nvideos  "})
        intents = _research_intents({"scenario_description": description})
        self.assertEqual(len(intents), len(RESEARCH_INTENTS) + 1)
        self.assertTrue(intents[-1].endswith("Let creators upload videos"))
        self.assertIsNone(_scenario_description({"description": ""}))

    async def test_llms_txt_supplies_links_when_docs_root_has_none(self):
        from oauth_investigation_api.worker.documentation_discovery import (
            SourceFetchBudget, _RetrievedSource,
        )
        long_text = "Attio REST API documentation for developers. " * 30
        root_html = ("<html><head><title>Attio Docs</title></head><body><p>" + long_text + "</p></body></html>").encode()
        llms = (
            "# Attio\n- [Connect an app through OAuth](https://docs.attio.com/rest-api/tutorials/connect-an-app-through-oauth.md)\n"
            "- [Pricing](https://docs.attio.com/pricing)\n- [Other](https://evil.test/oauth)\n"
        ).encode()

        async def fetcher(url, *, budget, allowed_redirect_hosts=None):
            if url == "https://docs.attio.com/llms.txt":
                return WorkerFetchResult(
                    requested_url=url, final_url=url, status_code=200,
                    headers={"content-type": "text/plain"}, body=llms, redirects_followed=0,
                )
            if url.startswith("https://docs.attio.com/"):
                return response(url, body=root_html)
            raise WorkerFetchError("http_status_blocked")

        stage = DocumentationDiscoveryStage(object(), fetcher=fetcher)
        sources: list = []
        await stage._probe_docs_subdomains(
            {"canonical_domain": "attio.com"}, sources, SourceFetchBudget(), "attio.com", [],
        )
        urls = [item.url for item in sources]
        self.assertIn("https://docs.attio.com/", urls)
        self.assertIn("https://docs.attio.com/rest-api/tutorials/connect-an-app-through-oauth", urls)
        self.assertNotIn("https://docs.attio.com/pricing", urls)
        self.assertFalse(any("evil.test" in url for url in urls))


class SourceDedupeTests(unittest.TestCase):
    def _source(self, url: str, content_hash: str | None, title: str = "Page"):
        from oauth_investigation_api.worker.documentation_discovery import _RetrievedSource
        return _RetrievedSource(
            source_id=uuid4(), url=url, title=title, category="oauth_setup", relevance="high",
            retrieval_status="retrieved", http_status=200, content_type="text/html",
            canonical_url=None, retrieved_at=None, content_hash=content_hash, excerpt="x",
            discovery_method="test",
        )

    def test_same_url_found_by_search_and_well_known_is_kept_once(self):
        from oauth_investigation_api.worker.documentation_discovery import _dedupe_sources
        root = self._source("https://example.com/docs", "a")
        searched = self._source("https://example.com/.well-known/openid-configuration", "b", "OpenID metadata")
        metadata = self._source("https://example.com/.well-known/openid-configuration", "b", "discovery metadata")
        other = self._source("https://example.com/other", "c")
        kept = _dedupe_sources([root, searched, metadata, other])
        self.assertEqual(kept, [root, searched, other])


class ResearchScoreTests(unittest.TestCase):
    def test_mcp_pages_rank_below_oauth_app_pages(self):
        from oauth_investigation_api.worker.documentation_discovery import _research_score
        app_page = _research_score("https://developers.example.com/docs/apps/oauth/create-app", "Create an OAuth app")
        mcp_page = _research_score("https://developers.example.com/ai-tools/mcp", "Example MCP Server OAuth")
        self.assertGreater(app_page, mcp_page)


class CandidateUrlTests(unittest.TestCase):
    def test_versioned_pages_rank_lower_and_encoded_fragments_are_dropped(self):
        from oauth_investigation_api.worker.documentation_discovery import (
            _official_candidate, _research_score, WELL_KNOWN_PATHS,
        )
        current = _research_score("https://developers.example.com/docs/facebook-login/overview/", "Facebook Login overview")
        old = _research_score("https://developers.example.com/docs/facebook-login/overview/v2.1/", "Facebook Login overview")
        self.assertGreater(current, old)
        self.assertEqual(
            _official_candidate("https://developers.example.com/docs/apps/review/faqs/%23graph-api", "example.com", "developers.example.com"),
            "https://developers.example.com/docs/apps/review/faqs/",
        )
        self.assertIn("/oauth/.well-known/openid-configuration", WELL_KNOWN_PATHS)
