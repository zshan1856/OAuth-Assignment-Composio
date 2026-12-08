"""Controlled Chromium integration test; all network responses are locally fulfilled."""
from __future__ import annotations

import os
import unittest

from oauth_investigation_api.worker.browser_execution import PlaywrightBrowserExecutor
from oauth_investigation_api.worker.safe_http import SourceFetchBudget, WorkerFetchResult


DOC_URL = "https://docs.example/oauth"


class FakePinnedFetcher:
    def __init__(self):
        self.calls = []

    async def __call__(self, url, **kwargs):
        self.calls.append(url)
        if url == DOC_URL:
            body = b"""<!doctype html>
<html><head><title>Example OAuth Docs</title>
<script src="/assets/extra.js"></script>
</head><body>
<h1>OAuth setup</h1>
<p>Use OAuth 2.0 authorization code flow.</p>
<img src="https://outside.example/tracker.png">
<script>
  window.open('https://outside.example/popup');
  fetch('/write', {method: 'POST', body: 'must-not-leave-browser'});
  try { new WebSocket('wss://outside.example/socket'); } catch (e) {}
</script>
</body></html>"""
            status = 200
            content_type = "text/html; charset=utf-8"
        elif url == "https://docs.example/assets/extra.js":
            body = b"document.body.dataset.extraLoaded = 'yes';"
            status = 200
            content_type = "application/javascript"
        else:
            body = b""
            status = 404
            content_type = "text/plain"
        return WorkerFetchResult(
            requested_url=url,
            final_url=url,
            status_code=status,
            headers={"content-type": content_type},
            body=body,
            redirects_followed=0,
        )


class FakeRedirectFetcher:
    def __init__(self):
        self.calls = []
        self.old_url = "https://docs.example/old"
        self.final_url = "https://docs.example/docs/oauth"

    async def __call__(self, url, **kwargs):
        self.calls.append(url)
        if url == self.old_url:
            body = b"""<!doctype html>
<html><head><title>Redirected OAuth Docs</title></head>
<body><h1>Setup</h1>
<p>Redirected OAuth requirement is visible.</p>
</body></html>"""
            content_type = "text/html; charset=utf-8"
            final_url = self.final_url
            status = 200
        else:
            body = b""
            content_type = "text/plain"
            final_url = url
            status = 404
        return WorkerFetchResult(
            requested_url=url,
            final_url=final_url,
            status_code=status,
            headers={"content-type": content_type},
            body=body,
            redirects_followed=1 if url == self.old_url else 0,
        )


@unittest.skipUnless(
    os.environ.get("RUN_PLAYWRIGHT_BROWSER_TESTS") == "1",
    "Real Chromium integration is enabled in the PostgreSQL 17 CI workflow.",
)
class BrowserExecutionPlaywrightTests(unittest.IsolatedAsyncioTestCase):
    async def test_browser_renders_approved_page_and_blocks_external_or_write_requests(self):
        fetcher = FakePinnedFetcher()
        item = {
            "test_run_id": "test-1",
            "test_type": "documentation_verification",
            "test_name": "Verify OAuth flow",
            "plan": {
                "source_refs": [{
                    "source_id": "source-1",
                    "source_url": DOC_URL,
                    "quote": "Use OAuth 2.0 authorization code flow.",
                }]
            },
        }
        async with PlaywrightBrowserExecutor(fetcher=fetcher) as browser:
            result = await browser.execute_test(
                item,
                allowed_hosts={"docs.example"},
                budget=SourceFetchBudget(),
            )

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.execution_result["outcome"], "quotes_visible")
        self.assertEqual(result.assertions[0]["status"], "passed")
        self.assertIn(DOC_URL, fetcher.calls)
        self.assertIn("https://docs.example/assets/extra.js", fetcher.calls)
        self.assertFalse(any("outside.example" in url for url in fetcher.calls))
        self.assertFalse(any(url.endswith("/write") for url in fetcher.calls))
        self.assertEqual(result.browser_metadata["cookies_persisted"], False)
        self.assertEqual(result.browser_metadata["service_workers"], "blocked")
        self.assertEqual(result.browser_metadata["downloads"], "disabled")
        self.assertEqual(result.browser_metadata["websockets"], "blocked")
        self.assertEqual(result.browser_metadata["websocket_policy"], "browser_context_route_web_socket_deny")
        self.assertFalse(any("outside.example" in url for url in fetcher.calls))

    async def test_safe_transport_follows_redirect_and_records_final_url(self):
        fetcher = FakeRedirectFetcher()
        item = {
            "test_run_id": "test-redirect",
            "test_type": "documentation_verification",
            "test_name": "Verify redirected OAuth page",
            "plan": {
                "source_refs": [{
                    "source_id": "source-redirect",
                    "source_url": fetcher.old_url,
                    "quote": "Redirected OAuth requirement is visible.",
                }]
            },
        }
        async with PlaywrightBrowserExecutor(fetcher=fetcher) as browser:
            result = await browser.execute_test(
                item,
                allowed_hosts={"docs.example"},
                budget=SourceFetchBudget(),
            )

        self.assertEqual(result.status, "completed", f"{result.execution_result}; calls={fetcher.calls}")
        self.assertEqual(
            result.execution_result["source_results"][0]["final_url"],
            fetcher.final_url,
        )
        self.assertEqual(fetcher.calls[0], fetcher.old_url)
        self.assertNotIn(fetcher.final_url, fetcher.calls)



if __name__ == "__main__":
    unittest.main()
