from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from uuid import uuid4

from oauth_investigation_api.worker.managed_oauth_lookup import (
    COMPOSIO_API_BASE,
    INPUT_CONTRACT,
    MANAGED_OAUTH_DIRECTORY_URL,
    OUTPUT_CONTRACT,
    ComposioManagedOAuthClient,
    ComposioManagedOAuthLookupStage,
    ManagedOAuthLookupError,
    _fetch_composio_json,
    _managed_config_summaries,
    _normalise_name,
    _select_candidate,
)
from oauth_investigation_api.worker.lease import WorkerLease


def toolkit(slug="github", name="GitHub", app_url="https://github.com"):
    return {
        "slug": slug,
        "name": name,
        "meta": {"app_url": app_url},
        "composio_managed_auth_schemes": ["oauth2"],
    }


def detail(slug="github", name="GitHub", app_url="https://github.com", schemes=None):
    return {
        "slug": slug,
        "name": name,
        "meta": {"app_url": app_url},
        "composio_managed_auth_schemes": ["oauth2"] if schemes is None else schemes,
        "composio_managed_auth": [
            {
                "managed_app_id": "ma_public_id",
                "is_default": True,
                "mode": "OAUTH2",
                "scopes": {"available": ["repo", "read:user"]},
                "user_scopes": {"available": ["user:email"]},
                "client_secret": "MUST_NOT_BE_STORED",
            }
        ],
    }


class FakeFetcher:
    def __init__(self, search_body=None, detail_body=None):
        self.search_body = search_body or {"items": [toolkit()]}
        self.detail_body = detail_body or detail()
        self.urls = []
        self.api_keys = []
        self.failures = {}

    async def __call__(self, url, *, api_key):
        self.urls.append(url)
        self.api_keys.append(api_key)
        if url in self.failures:
            raise self.failures[url]
        body = self.search_body if "/toolkits?" in url else self.detail_body
        return type("Response", (), {
            "status_code": 200,
            "body": json.dumps(body).encode(),
            "content_type": "application/json",
        })()


class ComposioManagedOAuthClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_name_and_domain_match_confirms_managed_oauth(self):
        fetcher = FakeFetcher()
        result = await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
            "GitHub", "github.com"
        )
        self.assertEqual(result["lookup_status"], "supported")
        self.assertEqual(result["match_method"], "exact_name_and_domain")
        self.assertEqual(result["toolkit"]["slug"], "github")
        self.assertEqual(result["toolkit"]["managed_auth_schemes"], ["oauth2"])
        self.assertEqual(result["managed_auth"][0]["managed_app_id"], "ma_public_id")
        self.assertEqual(result["managed_auth"][0]["scopes"]["available"], ["repo", "read:user"])
        serialized_safe_data = json.dumps(result["managed_auth"]) + "".join(source.excerpt for source in result["sources"])
        self.assertNotIn("client_secret", serialized_safe_data)
        self.assertNotIn("MUST_NOT_BE_STORED", serialized_safe_data)
        self.assertEqual(len(fetcher.urls), 2)
        self.assertEqual(fetcher.urls[0].split("?")[0], f"{COMPOSIO_API_BASE}/toolkits")
        self.assertEqual(fetcher.urls[1], f"{COMPOSIO_API_BASE}/toolkits/github")
        self.assertEqual(fetcher.api_keys, ["test-key", "test-key"])

    async def test_no_matching_toolkit_is_confirmed_unsupported(self):
        fetcher = FakeFetcher(search_body={"items": [toolkit("slack", "Slack", "https://slack.com")]})
        result = await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
            "GitHub", "github.com"
        )
        self.assertEqual(result["lookup_status"], "unsupported")
        self.assertEqual(result["match_method"], "no_identity_matched_toolkit")
        self.assertIsNone(result["toolkit"])
        self.assertEqual(len(fetcher.urls), 1)

    async def test_candidate_missing_both_identity_fields_is_ambiguous(self):
        fetcher = FakeFetcher(search_body={"items": [{"slug": "incomplete"}]})
        result = await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
            "GitHub", "github.com"
        )
        self.assertEqual(result["lookup_status"], "ambiguous")
        self.assertEqual(result["match_method"], "candidate_identity_unverifiable")
        self.assertEqual(len(fetcher.urls), 1)

    async def test_malformed_candidate_entry_is_ambiguous(self):
        fetcher = FakeFetcher(search_body={"items": [None]})
        result = await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
            "GitHub", "github.com"
        )
        self.assertEqual(result["lookup_status"], "ambiguous")
        self.assertEqual(result["match_method"], "candidate_identity_unverifiable")
        self.assertEqual(len(fetcher.urls), 1)

    async def test_unicode_names_remain_distinct_when_domains_are_shared(self):
        fetcher = FakeFetcher(
            search_body={"items": [toolkit("product-b", "应用乙", "https://shared.example")]},
            detail_body=detail("product-b", "应用乙", "https://shared.example"),
        )
        result = await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
            "应用甲", "shared.example"
        )
        self.assertEqual(result["lookup_status"], "ambiguous")
        self.assertEqual(result["match_method"], "domain_match_without_exact_name_match")
        self.assertEqual(len(fetcher.urls), 1)

    async def test_unicode_name_normalization_preserves_distinct_scripts(self):
        self.assertEqual(_normalise_name("应用甲"), "应用甲")
        self.assertEqual(_normalise_name("应用乙"), "应用乙")
        self.assertNotEqual(_normalise_name("应用甲"), _normalise_name("应用乙"))
        self.assertEqual(_normalise_name("ＡＰＰ １２"), "app 12")
        self.assertIsNone(_normalise_name("!!!"))

    async def test_name_only_match_is_ambiguous_not_accepted(self):
        fetcher = FakeFetcher(search_body={"items": [toolkit("github", "GitHub", "https://github-enterprise.example")]})
        result = await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
            "GitHub", "github.com"
        )
        self.assertEqual(result["lookup_status"], "ambiguous")
        self.assertEqual(result["match_method"], "name_match_without_verified_domain_match")
        self.assertEqual(len(fetcher.urls), 1)

    async def test_domain_match_without_exact_name_is_ambiguous(self):
        fetcher = FakeFetcher(search_body={"items": [toolkit("gdrive", "Google Drive", "https://drive.google.com")]},
                              detail_body=detail("gdrive", "Google Drive", "https://drive.google.com"))
        result = await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
            "Google Workspace", "drive.google.com"
        )
        self.assertEqual(result["lookup_status"], "ambiguous")
        self.assertEqual(result["match_method"], "domain_match_without_exact_name_match")
        self.assertEqual(len(fetcher.urls), 1)

    async def test_multiple_domain_matches_are_ambiguous(self):
        items = [
            toolkit("github", "GitHub", "https://github.com"),
            toolkit("github_enterprise", "GitHub Enterprise", "https://github.com"),
        ]
        fetcher = FakeFetcher(search_body={"items": items})
        result = await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
            "GitHub", "github.com"
        )
        self.assertEqual(result["lookup_status"], "ambiguous")
        self.assertEqual(len(fetcher.urls), 1)

    async def test_exact_match_plus_same_name_different_domain_is_ambiguous(self):
        items = [
            toolkit("github", "GitHub", "https://github.com"),
            toolkit("github_enterprise", "GitHub", "https://enterprise.example"),
        ]
        fetcher = FakeFetcher(search_body={"items": items})
        result = await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
            "GitHub", "github.com"
        )
        self.assertEqual(result["lookup_status"], "ambiguous")
        self.assertEqual(result["match_method"], "name_match_without_verified_domain_match")

    async def test_truncated_search_is_not_treated_as_unique(self):
        fetcher = FakeFetcher(search_body={"items": [toolkit()], "next_cursor": "next"})
        result = await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
            "GitHub", "github.com"
        )
        self.assertEqual(result["lookup_status"], "ambiguous")
        self.assertEqual(result["match_method"], "search_results_truncated")

    async def test_matched_toolkit_without_managed_oauth_requires_provider_setup(self):
        fetcher = FakeFetcher(detail_body=detail(schemes=["api_key"]))
        result = await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
            "GitHub", "github.com"
        )
        self.assertEqual(result["lookup_status"], "unsupported")
        self.assertTrue(result["provider_side_oauth_setup_required"])
        self.assertEqual(result["toolkit"]["managed_auth_schemes"], ["api_key"])

    async def test_missing_api_key_is_unavailable_not_unsupported(self):
        with self.assertRaises(ManagedOAuthLookupError) as raised:
            await ComposioManagedOAuthClient(None).lookup("GitHub", "github.com")
        self.assertEqual(raised.exception.reason_code, "api_key_missing")

    async def test_malformed_search_response_is_unavailable(self):
        fetcher = FakeFetcher(search_body={"unexpected": []})
        with self.assertRaises(ManagedOAuthLookupError) as raised:
            await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
                "GitHub", "github.com"
            )
        self.assertEqual(raised.exception.reason_code, "malformed_toolkit_search")

    async def test_detail_identity_mismatch_is_unavailable(self):
        fetcher = FakeFetcher(detail_body=detail("github", "GitHub", "https://attacker.example"))
        with self.assertRaises(ManagedOAuthLookupError) as raised:
            await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
                "GitHub", "github.com"
            )
        self.assertEqual(raised.exception.reason_code, "toolkit_detail_domain_mismatch")

    async def test_detail_slug_mismatch_is_unavailable(self):
        fetcher = FakeFetcher(detail_body=detail("other", "GitHub", "https://github.com"))
        with self.assertRaises(ManagedOAuthLookupError) as raised:
            await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
                "GitHub", "github.com"
            )
        self.assertEqual(raised.exception.reason_code, "toolkit_detail_identity_mismatch")

    async def test_detail_name_mismatch_is_unavailable(self):
        fetcher = FakeFetcher(
            detail_body=detail("github", "GitHub Enterprise", "https://github.com")
        )
        with self.assertRaises(ManagedOAuthLookupError) as raised:
            await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
                "GitHub", "github.com"
            )
        self.assertEqual(raised.exception.reason_code, "toolkit_detail_name_mismatch")

    async def test_invalid_managed_scheme_shape_is_unavailable(self):
        fetcher = FakeFetcher(detail_body={
            "slug": "github", "name": "GitHub", "meta": {"app_url": "https://github.com"},
            "composio_managed_auth_schemes": "oauth2",
        })
        with self.assertRaises(ManagedOAuthLookupError) as raised:
            await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
                "GitHub", "github.com"
            )
        self.assertEqual(raised.exception.reason_code, "malformed_managed_auth_schemes")

    async def test_toolkit_app_url_with_nonstandard_port_is_not_identity_evidence(self):
        fetcher = FakeFetcher(search_body={
            "items": [toolkit("github", "GitHub", "https://github.com:8443")]
        })
        result = await ComposioManagedOAuthClient("test-key", fetcher=fetcher).lookup(
            "GitHub", "github.com"
        )
        self.assertEqual(result["lookup_status"], "ambiguous")
        self.assertEqual(result["match_method"], "name_match_without_verified_domain_match")

    def test_managed_config_sanitizer_only_keeps_allowlisted_fields(self):
        sanitized = _managed_config_summaries([{
            "managed_app_id": "ma_123",
            "is_default": True,
            "mode": "OAUTH2",
            "scopes": {"available": ["read"]},
            "client_id": "secret-client-id",
            "client_secret": "secret-client-secret",
            "authorization_url": "https://private.example",
        }])
        serialized = json.dumps(sanitized)
        self.assertIn("ma_123", serialized)
        self.assertNotIn("client_id", serialized)
        self.assertNotIn("client_secret", serialized)
        self.assertNotIn("authorization_url", serialized)


class ManagedOAuthLookupStageTests(unittest.IsolatedAsyncioTestCase):
    async def test_unavailable_is_persisted_as_lookup_result_not_stage_crash(self):
        lease = WorkerLease(
            run_id=uuid4(),
            investigation_id=uuid4(),
            run_number=1,
            execution_mode="initial",
            lease_generation=1,
            lease_expires_at=datetime.now(timezone.utc),
            lease_capability="a" * 64,
        )
        stage = ComposioManagedOAuthLookupStage(object(), api_key=None)
        snapshot = {
            "application_id": uuid4(),
            "canonical_name": "GitHub",
            "canonical_domain": "github.com",
            "investigation_id": lease.investigation_id,
            "execution_mode": "initial",
            "trace_id": uuid4(),
        }
        stage._begin_stage = lambda _lease: (
            snapshot, uuid4(), 1, datetime.now(timezone.utc), uuid4(), None
        )
        persisted = {}
        stage._persist_result = lambda *args: persisted.update({
            "sources": args[6], "output": args[7]
        })
        execution = await stage.execute(lease)
        self.assertEqual(execution.status, "unavailable")
        self.assertEqual(execution.reason, "api_key_missing")
        self.assertEqual(persisted["output"]["contract_version"], OUTPUT_CONTRACT)
        self.assertEqual(persisted["output"]["lookup_status"], "unavailable")
        self.assertEqual(persisted["output"]["limitations"], ["api_key_missing"])
        self.assertEqual(persisted["output"]["directory"]["documentation_url"], MANAGED_OAUTH_DIRECTORY_URL)


class _FakeResolver:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


class _FakeConnector:
    def __init__(self, **kwargs):
        self.closed = False

    async def close(self):
        self.closed = True


class _FakeContent:
    def __init__(self, body):
        self.body = body

    async def iter_chunked(self, size):
        for offset in range(0, len(self.body), size):
            yield self.body[offset:offset + size]


class _FakeResponse:
    def __init__(self, status=200, headers=None, body=b'{"items":[]}'):
        self.status = status
        self.headers = headers or {"content-type": "application/json"}
        self.content = _FakeContent(body)


class _FakeRequest:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error

    async def __aenter__(self):
        if self.error:
            raise self.error
        return self.response

    async def __aexit__(self, *args):
        return False


class _FakeSession:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def get(self, url, *, allow_redirects):
        if allow_redirects is not False:
            raise AssertionError("Composio API redirects must be disabled.")
        return _FakeRequest(self.response, self.error)


class ComposioTransportTests(unittest.IsolatedAsyncioTestCase):
    async def _fetch_with(self, response=None, error=None, url=None):
        resolver = _FakeResolver()
        connector = _FakeConnector()
        session = _FakeSession(response, error)
        with (
            patch("oauth_investigation_api.worker.managed_oauth_lookup.PinnedPublicResolver",
                  return_value=resolver),
            patch("oauth_investigation_api.worker.managed_oauth_lookup.aiohttp.TCPConnector",
                  return_value=connector),
            patch("oauth_investigation_api.worker.managed_oauth_lookup.aiohttp.ClientSession",
                  return_value=session),
        ):
            result = await _fetch_composio_json(
                url or f"{COMPOSIO_API_BASE}/toolkits?search=GitHub",
                api_key="test-key",
            )
        self.assertTrue(resolver.closed)
        self.assertTrue(connector.closed)
        return result

    async def test_redirect_is_rejected(self):
        with self.assertRaises(ManagedOAuthLookupError) as raised:
            await self._fetch_with(_FakeResponse(status=302, headers={"location": "https://attacker.example"}))
        self.assertEqual(raised.exception.reason_code, "unexpected_redirect")

    async def test_non_json_content_type_is_rejected(self):
        with self.assertRaises(ManagedOAuthLookupError) as raised:
            await self._fetch_with(_FakeResponse(headers={"content-type": "text/html"}))
        self.assertEqual(raised.exception.reason_code, "unexpected_content_type")

    async def test_oversized_declared_response_is_rejected(self):
        with self.assertRaises(ManagedOAuthLookupError) as raised:
            await self._fetch_with(_FakeResponse(headers={
                "content-type": "application/json", "content-length": str(1024 * 1024 + 1)
            }))
        self.assertEqual(raised.exception.reason_code, "response_too_large")

    async def test_oversized_streamed_response_is_rejected(self):
        with self.assertRaises(ManagedOAuthLookupError) as raised:
            await self._fetch_with(_FakeResponse(body=b"x" * (1024 * 1024 + 1)))
        self.assertEqual(raised.exception.reason_code, "response_too_large")

    async def test_authentication_and_rate_limit_errors_are_distinguished(self):
        for status, expected in ((401, "authentication_failed"), (403, "authentication_failed"),
                                 (429, "rate_limited")):
            with self.subTest(status=status):
                with self.assertRaises(ManagedOAuthLookupError) as raised:
                    await self._fetch_with(_FakeResponse(status=status))
                self.assertEqual(raised.exception.reason_code, expected)

    async def test_timeout_is_reported_as_network_unavailable(self):
        with self.assertRaises(ManagedOAuthLookupError) as raised:
            await self._fetch_with(error=asyncio.TimeoutError())
        self.assertEqual(raised.exception.reason_code, "network_unavailable")

    async def test_unapproved_destination_is_rejected_before_transport(self):
        with patch("oauth_investigation_api.worker.managed_oauth_lookup.PinnedPublicResolver") as resolver:
            with self.assertRaises(ManagedOAuthLookupError) as raised:
                await _fetch_composio_json(
                    "https://attacker.example/api/v3.1/toolkits", api_key="test-key"
                )
        self.assertEqual(raised.exception.reason_code, "composio_destination_rejected")
        resolver.assert_not_called()
