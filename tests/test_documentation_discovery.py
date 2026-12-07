from __future__ import annotations

import unittest
from datetime import datetime, timezone
from uuid import uuid4

from oauth_investigation_api.worker.documentation_discovery import (
    MAX_SOURCE_PAGES,
    DocumentationDiscoveryStage,
    _category_for,
    _discover_links,
    _normalise_candidate_url,
    _parse_documentation,
)
from oauth_investigation_api.worker.lease import WorkerLease
from oauth_investigation_api.worker.safe_http import SourceFetchBudget, WorkerFetchResult

ROOT = "https://developers.example.test/oauth"
HTML = b"""<!doctype html><html><head>
<title>Example Developer Documentation</title>
<link rel="canonical" href="https://developers.example.test/oauth">
</head><body>
<h1>Developer documentation</h1>
<a href="/oauth/setup">OAuth setup</a>
<a href="/apps/register">Register an application</a>
<a href="/settings/permissions">Configure scopes and permissions</a>
<a href="/policies/app-review">App approval and verification</a>
<a href="https://other.example.test/oauth">External OAuth docs</a>
<a href="javascript:alert(1)">Unsafe</a>
</body></html>"""


def response(url: str, body: bytes = HTML) -> WorkerFetchResult:
    return WorkerFetchResult(
        requested_url=url,
        final_url=url,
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
        self.assertIn((" /oauth/setup".strip(), "OAuth setup"), page.links)
        self.assertIn("Developer documentation", page.body_text)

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

    async def __call__(self, url: str, *, budget):
        self.urls.append(url)
        self.budgets.append(budget)
        return response(url)



class DocumentationDiscoveryRedirectTests(unittest.IsolatedAsyncioTestCase):
    async def test_cross_host_redirect_is_rejected_as_untrusted_source(self):
        class RedirectFetcher:
            async def __call__(self, url, *, budget):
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
        stage = DocumentationDiscoveryStage(object(), fetcher=fetcher)
        snapshot = {
            "application_id": uuid4(),
            "canonical_name": "Example",
            "canonical_domain": "example.test",
            "developer_url": ROOT,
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
        self.assertEqual(len(fetcher.urls), min(MAX_SOURCE_PAGES, 5))
        self.assertEqual(len({id(item) for item in fetcher.budgets}), 1)
        self.assertEqual(persisted["blocked"], False)
        self.assertEqual(persisted["output"]["contract_version"], "documentation_discovery.output.v1")
        self.assertEqual(persisted["output"]["coverage"]["oauth_setup"], "found")
        self.assertEqual(persisted["output"]["coverage"]["application_registration"], "found")
        self.assertEqual(persisted["output"]["coverage"]["provider_configuration"], "found")
        self.assertEqual(persisted["output"]["coverage"]["approval_and_verification"], "found")
        self.assertTrue(all(item["authority"] == "official" for item in persisted["output"]["sources"]))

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

        async def fail(_url, *, budget):
            from oauth_investigation_api.worker.safe_http import WorkerFetchError
            raise WorkerFetchError("dns_no_addresses")

        stage = DocumentationDiscoveryStage(object(), fetcher=fail)
        snapshot = {
            "application_id": uuid4(),
            "canonical_name": "Example",
            "canonical_domain": "example.test",
            "developer_url": ROOT,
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
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.source_count, 1)
        self.assertEqual(persisted["sources"][0].retrieval_status, "inaccessible")
        self.assertIn("could not be fully retrieved", persisted["output"]["limitations"][0])


if __name__ == "__main__":
    unittest.main()
