"""Worker HTTPS egress tests; DNS and HTTP are fully synthetic/mocked."""

import asyncio
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import aiohttp
import dns.exception
import dns.resolver

from oauth_investigation_api.worker.safe_http import (
    MAX_REDIRECTS,
    PinnedPublicResolver,
    SourceFetchBudget,
    WorkerFetchError,
    fetch_https_url,
)


class FakeDnsResolver:
    def __init__(self, answers=None, errors=None, delay=0):
        self.answers = answers or {}
        self.errors = errors or {}
        self.delay = delay
        self.calls = []

    async def resolve(
        self,
        qname,
        rdtype,
        *,
        lifetime,
        search,
        raise_on_no_answer,
    ):
        self.calls.append((qname, rdtype, lifetime, search, raise_on_no_answer))
        if self.delay:
            await asyncio.sleep(self.delay)
        error = self.errors.get(rdtype)
        if error is not None:
            raise error
        addresses = self.answers.get(rdtype, ())
        if not addresses:
            return SimpleNamespace(rrset=None)
        return SimpleNamespace(
            rrset=[SimpleNamespace(address=value) for value in addresses]
        )


class FakeDnsFactory:
    def __init__(self, answer_sets):
        self.answer_sets = list(answer_sets)
        self.instances = []

    def __call__(self, *, configure):
        if configure is not True:
            raise AssertionError("Resolver must use explicit system resolver configuration.")
        answers = self.answer_sets[min(len(self.instances), len(self.answer_sets) - 1)]
        resolver = FakeDnsResolver(answers)
        self.instances.append(resolver)
        return resolver


class FakeContent:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    async def iter_chunked(self, size):
        for chunk in self.chunks:
            yield chunk


class FakeResponse:
    def __init__(self, status, headers=None, chunks=()):
        self.status = status
        self.headers = headers or {}
        self.content = FakeContent(chunks)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakeRequestContext:
    def __init__(self, session, parsed_url, response, delay=0):
        self.session = session
        self.parsed_url = parsed_url
        self.response = response
        self.delay = delay

    async def __aenter__(self):
        # Simulate the connector's resolver call immediately before TCP connect.
        await self.session.connector._resolver.resolve(
            self.parsed_url.hostname,
            443,
            family=socket.AF_UNSPEC,
        )
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.response

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakeSession:
    def __init__(self, responses, connector, **kwargs):
        self.responses = list(responses)
        self.connector = connector
        self.kwargs = kwargs
        self.requests = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def get(self, url, *, allow_redirects, timeout):
        self.requests.append((url, allow_redirects, timeout))
        return FakeRequestContext(
            self,
            urlsplit(url),
            self.responses.pop(0),
        )


class WorkerFetchLimitTests(unittest.TestCase):
    def test_source_fetch_budget_cannot_exceed_approved_sixty_seconds(self):
        with self.assertRaises(ValueError):
            SourceFetchBudget(total_seconds=60.001)

    def test_worker_resolver_cannot_raise_approved_dns_timeouts(self):
        with self.assertRaises(ValueError):
            PinnedPublicResolver(query_lifetime_seconds=2.001)
        with self.assertRaises(ValueError):
            PinnedPublicResolver(resolution_deadline_seconds=2.501)


class WorkerPinnedResolverTests(unittest.IsolatedAsyncioTestCase):
    async def test_resolver_returns_only_validated_numeric_pins(self):
        factory = FakeDnsFactory([
            {"A": ["8.8.8.8", "1.1.1.1"], "AAAA": ["2606:4700:4700::1111"]}
        ])
        resolver = PinnedPublicResolver(resolver_factory=factory)
        result = await resolver.resolve("Example.COM", 443, socket.AF_UNSPEC)

        self.assertEqual(
            [entry["host"] for entry in result],
            ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"],
        )
        self.assertTrue(all(entry["hostname"] == "Example.COM" for entry in result))
        self.assertTrue(all(entry["port"] == 443 for entry in result))
        self.assertTrue(all(entry["flags"] & socket.AI_NUMERICHOST for entry in result))
        self.assertEqual(
            {(call[0], call[1], call[3], call[4]) for call in factory.instances[0].calls},
            {
                ("example.com.", "A", False, False),
                ("example.com.", "AAAA", False, False),
            },
        )

    async def test_aiohttp_connector_consumes_numeric_pin_without_second_dns_lookup(self):
        factory = FakeDnsFactory([
            {"A": ["8.8.8.8"], "AAAA": ["2606:4700:4700::1111"]}
        ])
        resolver = PinnedPublicResolver(resolver_factory=factory)
        connector = aiohttp.TCPConnector(
            resolver=resolver,
            use_dns_cache=False,
            force_close=True,
            ssl=True,
        )
        try:
            resolved = await connector._resolve_host("example.com", 443)
            self.assertEqual(
                [item["host"] for item in resolved],
                ["8.8.8.8", "2606:4700:4700::1111"],
            )
            self.assertTrue(all(item["hostname"] == "example.com" for item in resolved))
            self.assertFalse(connector.use_dns_cache)
            self.assertTrue(connector._force_close)
            self.assertIs(connector._ssl, True)
            self.assertEqual(len(factory.instances), 1)
            self.assertEqual(
                [call[1] for call in factory.instances[0].calls],
                ["A", "AAAA"],
            )
        finally:
            await connector.close()
            await resolver.close()

    async def test_resolver_rechecks_dns_on_every_connection_request(self):
        factory = FakeDnsFactory([
            {"A": ["8.8.8.8"], "AAAA": []},
            {"A": ["1.1.1.1"], "AAAA": []},
        ])
        resolver = PinnedPublicResolver(resolver_factory=factory)
        first = await resolver.resolve("example.com")
        second = await resolver.resolve("example.com")
        self.assertEqual(first[0]["host"], "8.8.8.8")
        self.assertEqual(second[0]["host"], "1.1.1.1")
        self.assertEqual(len(factory.instances), 2)

    async def test_no_addresses_from_either_family_fails_closed(self):
        factory = FakeDnsFactory([{"A": [], "AAAA": []}])
        resolver = PinnedPublicResolver(resolver_factory=factory)
        with self.assertRaises(WorkerFetchError) as caught:
            await resolver.resolve("example.com")
        self.assertEqual(caught.exception.reason_code, "dns_no_addresses")

    async def test_nxdomain_fails_closed(self):
        resolver = PinnedPublicResolver(
            resolver_factory=lambda **kwargs: FakeDnsResolver(
                errors={"A": dns.resolver.NXDOMAIN()}
            )
        )
        with self.assertRaises(WorkerFetchError) as caught:
            await resolver.resolve("example.com")
        self.assertEqual(caught.exception.reason_code, "dns_resolution_failed")

    async def test_nodata_in_one_family_is_allowed(self):
        factory = FakeDnsFactory([{"A": ["8.8.4.4"], "AAAA": []}])
        resolver = PinnedPublicResolver(resolver_factory=factory)
        result = await resolver.resolve("example.com")
        self.assertEqual([entry["host"] for entry in result], ["8.8.4.4"])

    async def test_family_filter_does_not_skip_validation_of_other_family(self):
        factory = FakeDnsFactory([
            {"A": ["8.8.8.8"], "AAAA": ["fc00::1"]}
        ])
        resolver = PinnedPublicResolver(resolver_factory=factory)
        with self.assertRaises(WorkerFetchError) as caught:
            await resolver.resolve("example.com", family=socket.AF_INET)
        self.assertEqual(caught.exception.reason_code, "non_public_address")

    async def test_mixed_public_and_private_answers_fail_closed(self):
        factory = FakeDnsFactory([
            {"A": ["8.8.8.8", "10.0.0.1"], "AAAA": []}
        ])
        resolver = PinnedPublicResolver(resolver_factory=factory)
        with self.assertRaises(WorkerFetchError) as caught:
            await resolver.resolve("example.com")
        self.assertEqual(caught.exception.reason_code, "non_public_address")
        self.assertNotIn("10.0.0.1", str(caught.exception))

    async def test_prohibited_ipv6_translation_answer_is_rejected(self):
        factory = FakeDnsFactory([
            {"A": [], "AAAA": ["::ffff:8.8.8.8"]}
        ])
        resolver = PinnedPublicResolver(resolver_factory=factory)
        with self.assertRaises(WorkerFetchError):
            await resolver.resolve("example.com")

    async def test_dns_failure_in_either_family_rejects(self):
        resolver = PinnedPublicResolver(
            resolver_factory=lambda **kwargs: FakeDnsResolver(
                {"A": ["8.8.8.8"]},
                {"AAAA": dns.resolver.NoNameservers()},
            )
        )
        with self.assertRaises(WorkerFetchError) as caught:
            await resolver.resolve("example.com")
        self.assertEqual(caught.exception.reason_code, "dns_resolution_failed")

    async def test_dns_timeout_fails_closed(self):
        resolver = PinnedPublicResolver(
            resolver_factory=lambda **kwargs: FakeDnsResolver(
                {"A": ["8.8.8.8"]}, delay=0.05
            ),
            resolution_deadline_seconds=0.005,
        )
        with self.assertRaises(WorkerFetchError) as caught:
            await resolver.resolve("example.com")
        self.assertEqual(caught.exception.reason_code, "dns_resolution_timeout")

    async def test_invalid_hostname_is_rejected_before_dns(self):
        factory = FakeDnsFactory([{"A": ["8.8.8.8"], "AAAA": []}])
        resolver = PinnedPublicResolver(resolver_factory=factory)
        with self.assertRaises(WorkerFetchError):
            await resolver.resolve("127.0.0.1")
        self.assertEqual(factory.instances, [])

    async def test_non_default_port_is_rejected(self):
        factory = FakeDnsFactory([{"A": ["8.8.8.8"], "AAAA": []}])
        resolver = PinnedPublicResolver(resolver_factory=factory)
        with self.assertRaises(WorkerFetchError):
            await resolver.resolve("example.com", 8443)
        self.assertEqual(factory.instances, [])

    async def test_closed_resolver_refuses_future_resolution(self):
        factory = FakeDnsFactory([{"A": ["8.8.8.8"], "AAAA": []}])
        resolver = PinnedPublicResolver(resolver_factory=factory)
        await resolver.close()
        with self.assertRaises(WorkerFetchError) as caught:
            await resolver.resolve("example.com")
        self.assertEqual(caught.exception.reason_code, "resolver_closed")


class WorkerSafeHttpTests(unittest.IsolatedAsyncioTestCase):
    def _patch_session(self, responses, factory):
        captured = {}

        def session_factory(*args, **kwargs):
            options = dict(kwargs)
            connector = options.pop("connector")
            session = FakeSession(responses, connector, **options)
            captured["session"] = session
            return session

        return (
            patch("oauth_investigation_api.worker.safe_http.aiohttp.ClientSession", session_factory),
            captured,
        )

    async def test_fetch_uses_no_proxy_no_cookie_no_dns_cache_and_force_close(self):
        factory = FakeDnsFactory([{"A": ["8.8.8.8"], "AAAA": []}])
        response = FakeResponse(
            200,
            {
                "Content-Type": "text/html",
                "Content-Length": "5",
                "Set-Cookie": "session=secret",
                "Server": "private-server-name",
            },
            [b"hello"],
        )
        patcher, captured = self._patch_session([response], factory)
        with patcher:
            result = await fetch_https_url(
                "https://example.com/docs",
                budget=SourceFetchBudget(),
                resolver_factory=factory,
            )

        session = captured["session"]
        connector = session.connector
        self.assertFalse(connector.use_dns_cache)
        self.assertTrue(connector._force_close)
        self.assertFalse(session.kwargs["trust_env"])
        self.assertIsInstance(session.kwargs["cookie_jar"], aiohttp.DummyCookieJar)
        self.assertFalse(session.kwargs["auto_decompress"])
        self.assertEqual(session.requests[0][0], "https://example.com/docs")
        self.assertEqual(session.requests[0][1], False)
        self.assertEqual(result.requested_url, "https://example.com/docs")
        self.assertEqual(result.body, b"hello")
        self.assertEqual(result.headers, {
            "content-type": "text/html",
            "content-length": "5",
        })
        self.assertNotIn("Set-Cookie", result.headers)
        self.assertNotIn("Server", result.headers)

    async def test_redirect_is_manual_and_uses_fresh_dns_pin_for_new_host(self):
        factory = FakeDnsFactory([
            {"A": ["8.8.8.8"], "AAAA": []},
            {"A": ["1.1.1.1"], "AAAA": []},
        ])
        responses = [
            FakeResponse(302, {"Location": "https://redirect.example/new"}),
            FakeResponse(200, {"Content-Type": "text/plain"}, [b"done"]),
        ]
        patcher, captured = self._patch_session(responses, factory)
        with patcher:
            result = await fetch_https_url(
                "https://example.com/start",
                budget=SourceFetchBudget(),
                resolver_factory=factory,
            )

        session = captured["session"]
        self.assertEqual(len(session.requests), 2)
        self.assertTrue(all(request[1] is False for request in session.requests))
        self.assertEqual(result.redirects_followed, 1)
        self.assertEqual(result.final_url, "https://redirect.example/new")
        self.assertEqual(len(factory.instances), 2)
        self.assertEqual(factory.instances[0].calls[0][0], "example.com.")
        self.assertEqual(factory.instances[1].calls[0][0], "redirect.example.")

    async def test_redirect_host_allowlist_rejects_cross_host_before_next_request(self):
        factory = FakeDnsFactory([{"A": ["8.8.8.8"], "AAAA": []}])
        patcher, captured = self._patch_session(
            [FakeResponse(302, {"Location": "https://redirect.example/next"})],
            factory,
        )
        with patcher:
            with self.assertRaises(WorkerFetchError) as caught:
                await fetch_https_url(
                    "https://docs.example.com/start",
                    budget=SourceFetchBudget(),
                    resolver_factory=factory,
                    allowed_redirect_hosts=frozenset({"docs.example.com"}),
                )
        self.assertEqual(caught.exception.reason_code, "redirect_host_not_allowed")
        self.assertEqual(len(captured["session"].requests), 1)
        self.assertEqual(len(factory.instances), 1)

    async def test_sensitive_redirect_query_is_rejected_before_next_request(self):
        factory = FakeDnsFactory([{"A": ["8.8.8.8"], "AAAA": []}])
        patcher, captured = self._patch_session(
            [FakeResponse(302, {"Location": "https://docs.example/next?code=secret"})],
            factory,
        )
        with patcher:
            with self.assertRaises(WorkerFetchError) as caught:
                await fetch_https_url(
                    "https://docs.example/start",
                    budget=SourceFetchBudget(),
                    resolver_factory=factory,
                    allowed_redirect_hosts=frozenset({"docs.example"}),
                    reject_sensitive_redirect_queries=True,
                )
        self.assertEqual(caught.exception.reason_code, "sensitive_redirect_query_rejected")
        self.assertEqual(len(captured["session"].requests), 1)
        self.assertEqual(len(factory.instances), 1)

    async def test_redirect_host_allowlist_accepts_verified_same_host(self):
        factory = FakeDnsFactory([
            {"A": ["8.8.8.8"], "AAAA": []},
            {"A": ["1.1.1.1"], "AAAA": []},
        ])
        patcher, captured = self._patch_session(
            [
                FakeResponse(302, {"Location": "/oauth/setup"}),
                FakeResponse(200, {"Content-Type": "text/plain"}, [b"done"]),
            ],
            factory,
        )
        with patcher:
            result = await fetch_https_url(
                "https://docs.example.com/start",
                budget=SourceFetchBudget(),
                resolver_factory=factory,
                allowed_redirect_hosts=frozenset({"docs.example.com"}),
            )
        self.assertEqual(result.final_url, "https://docs.example.com/oauth/setup")
        self.assertEqual(len(captured["session"].requests), 2)

    async def test_redirect_dns_rebinding_to_private_address_is_blocked(self):
        factory = FakeDnsFactory([
            {"A": ["8.8.8.8"], "AAAA": []},
            {"A": ["10.0.0.8"], "AAAA": []},
        ])
        responses = [
            FakeResponse(302, {"Location": "https://example.com/next"}),
            FakeResponse(200, {}, [b"must-not-be-read"]),
        ]
        patcher, captured = self._patch_session(responses, factory)
        with patcher:
            with self.assertRaises(WorkerFetchError) as caught:
                await fetch_https_url(
                    "https://example.com/start",
                    budget=SourceFetchBudget(),
                    resolver_factory=factory,
                )
        self.assertEqual(caught.exception.reason_code, "non_public_address")
        self.assertEqual(len(captured["session"].requests), 2)
        self.assertEqual(len(factory.instances), 2)

    async def test_https_downgrade_redirect_is_rejected_before_next_connection(self):
        factory = FakeDnsFactory([{"A": ["8.8.8.8"], "AAAA": []}])
        patcher, captured = self._patch_session(
            [FakeResponse(302, {"Location": "http://internal.example/"})],
            factory,
        )
        with patcher:
            with self.assertRaises(WorkerFetchError) as caught:
                await fetch_https_url(
                    "https://example.com/start",
                    budget=SourceFetchBudget(),
                    resolver_factory=factory,
                )
        self.assertEqual(caught.exception.reason_code, "destination_rejected")
        self.assertEqual(len(captured["session"].requests), 1)
        self.assertEqual(len(factory.instances), 1)

    async def test_redirect_to_ip_literal_or_non_default_port_is_rejected(self):
        for location in ("https://127.0.0.1/", "https://redirect.example:8443/"):
            with self.subTest(location=location):
                factory = FakeDnsFactory([{"A": ["8.8.8.8"], "AAAA": []}])
                patcher, captured = self._patch_session(
                    [FakeResponse(302, {"Location": location})],
                    factory,
                )
                with patcher:
                    with self.assertRaises(WorkerFetchError):
                        await fetch_https_url(
                            "https://example.com/start",
                            budget=SourceFetchBudget(),
                            resolver_factory=factory,
                        )
                self.assertEqual(len(captured["session"].requests), 1)

    async def test_redirect_limit_is_enforced(self):
        factory = FakeDnsFactory([
            {"A": ["8.8.8.8"], "AAAA": []}
        ] * (MAX_REDIRECTS + 1))
        responses = [
            FakeResponse(302, {"Location": f"https://redirect{i}.example/"})
            for i in range(MAX_REDIRECTS + 1)
        ]
        patcher, captured = self._patch_session(responses, factory)
        with patcher:
            with self.assertRaises(WorkerFetchError) as caught:
                await fetch_https_url(
                    "https://example.com/start",
                    budget=SourceFetchBudget(),
                    resolver_factory=factory,
                )
        self.assertEqual(caught.exception.reason_code, "redirect_limit_exceeded")
        self.assertEqual(len(captured["session"].requests), MAX_REDIRECTS + 1)

    async def test_streamed_response_body_limit_is_enforced_without_content_length(self):
        factory = FakeDnsFactory([{"A": ["8.8.8.8"], "AAAA": []}])
        patcher, _ = self._patch_session(
            [FakeResponse(200, {}, [b"1234", b"5678"])],
            factory,
        )
        with patcher:
            with self.assertRaises(WorkerFetchError) as caught:
                await fetch_https_url(
                    "https://example.com/",
                    budget=SourceFetchBudget(),
                    resolver_factory=factory,
                    max_response_bytes=5,
                )
        self.assertEqual(caught.exception.reason_code, "response_too_large")

    async def test_response_body_at_exact_limit_is_accepted(self):
        factory = FakeDnsFactory([{"A": ["8.8.8.8"], "AAAA": []}])
        patcher, _ = self._patch_session(
            [FakeResponse(200, {"Content-Length": "5"}, [b"12345"])],
            factory,
        )
        with patcher:
            result = await fetch_https_url(
                "https://example.com/",
                budget=SourceFetchBudget(),
                resolver_factory=factory,
                max_response_bytes=5,
            )
        self.assertEqual(result.body, b"12345")

    async def test_declared_response_body_limit_is_enforced(self):
        factory = FakeDnsFactory([{"A": ["8.8.8.8"], "AAAA": []}])
        patcher, _ = self._patch_session(
            [FakeResponse(200, {"Content-Length": "6"}, [])],
            factory,
        )
        with patcher:
            with self.assertRaises(WorkerFetchError) as caught:
                await fetch_https_url(
                    "https://example.com/",
                    budget=SourceFetchBudget(),
                    resolver_factory=factory,
                    max_response_bytes=5,
                )
        self.assertEqual(caught.exception.reason_code, "response_too_large")

    async def test_compressed_response_is_rejected_to_keep_size_bound_unambiguous(self):
        factory = FakeDnsFactory([{"A": ["8.8.8.8"], "AAAA": []}])
        patcher, _ = self._patch_session(
            [FakeResponse(200, {"Content-Encoding": "gzip"}, [b"compressed"])],
            factory,
        )
        with patcher:
            with self.assertRaises(WorkerFetchError) as caught:
                await fetch_https_url(
                    "https://example.com/",
                    budget=SourceFetchBudget(),
                    resolver_factory=factory,
                )
        self.assertEqual(caught.exception.reason_code, "unsupported_content_encoding")

    async def test_name_input_and_http_scheme_are_rejected_before_session(self):
        for url in ("example.com", "http://example.com/"):
            with self.subTest(url=url):
                with patch(
                    "oauth_investigation_api.worker.safe_http.aiohttp.ClientSession"
                ) as session:
                    with self.assertRaises(WorkerFetchError):
                        await fetch_https_url(url, budget=SourceFetchBudget())
                session.assert_not_called()

    async def test_shared_budget_is_cumulative_across_multiple_urls(self):
        factory = FakeDnsFactory([
            {"A": ["8.8.8.8"], "AAAA": []},
            {"A": ["1.1.1.1"], "AAAA": []},
        ])
        budget = SourceFetchBudget(total_seconds=0.2)

        async def run_one(url, delay):
            class DelayedSession(FakeSession):
                def get(self, request_url, *, allow_redirects, timeout):
                    self.requests.append((request_url, allow_redirects, timeout))
                    return FakeRequestContext(
                        self,
                        urlsplit(request_url),
                        FakeResponse(200, {}, [b"ok"]),
                        delay=delay,
                    )

            captured = {}

            def session_factory(*args, **kwargs):
                options = dict(kwargs)
                connector = options.pop("connector")
                session = DelayedSession([], connector, **options)
                captured["session"] = session
                return session

            with patch(
                "oauth_investigation_api.worker.safe_http.aiohttp.ClientSession",
                session_factory,
            ):
                return await fetch_https_url(
                    url,
                    budget=budget,
                    resolver_factory=factory,
                    per_request_timeout_seconds=0.5,
                )

        first = await run_one("https://first.example/", 0.02)
        self.assertEqual(first.body, b"ok")
        with self.assertRaises(WorkerFetchError) as caught:
            await run_one("https://second.example/", 0.25)
        self.assertEqual(caught.exception.reason_code, "source_fetch_budget_exceeded")

    async def test_request_timeout_is_sanitized(self):
        factory = FakeDnsFactory([{"A": ["8.8.8.8"], "AAAA": []}])

        class SlowSession(FakeSession):
            def get(self, url, *, allow_redirects, timeout):
                self.requests.append((url, allow_redirects, timeout))
                return FakeRequestContext(
                    self,
                    urlsplit(url),
                    FakeResponse(200, {}, [b"late"]),
                    delay=0.05,
                )

        captured = {}

        def session_factory(*args, **kwargs):
            options = dict(kwargs)
            connector = options.pop("connector")
            session = SlowSession([], connector, **options)
            captured["session"] = session
            return session

        with patch(
            "oauth_investigation_api.worker.safe_http.aiohttp.ClientSession",
            session_factory,
        ):
            with self.assertRaises(WorkerFetchError) as caught:
                await fetch_https_url(
                    "https://example.com/",
                    budget=SourceFetchBudget(total_seconds=1),
                    resolver_factory=factory,
                    per_request_timeout_seconds=0.005,
                )
        self.assertEqual(caught.exception.reason_code, "request_timeout")


if __name__ == "__main__":
    unittest.main()
