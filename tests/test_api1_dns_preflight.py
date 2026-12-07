"""API 1 DNS preflight tests. All DNS answers are synthetic; no network is used."""

import asyncio
from types import SimpleNamespace
import unittest

import dns.exception
import dns.resolver

from oauth_investigation_api.api1_dns_preflight import (
    Api1DnsPreflightError,
    preflight_public_hostname,
)


class FakeResolver:
    def __init__(self, answers=None, errors=None, delays=None):
        self.answers = answers or {}
        self.errors = errors or {}
        self.delays = delays or {}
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
        self.calls.append(
            {
                "qname": qname,
                "rdtype": rdtype,
                "lifetime": lifetime,
                "search": search,
                "raise_on_no_answer": raise_on_no_answer,
            }
        )
        delay = self.delays.get(rdtype, 0)
        if delay:
            await asyncio.sleep(delay)
        error = self.errors.get(rdtype)
        if error is not None:
            raise error
        values = self.answers.get(rdtype, ())
        if not values:
            return SimpleNamespace(rrset=None)
        return SimpleNamespace(
            rrset=[SimpleNamespace(address=value) for value in values]
        )


class Api1DnsPreflightTests(unittest.IsolatedAsyncioTestCase):
    async def test_accepts_public_ipv4_and_ipv6_and_returns_no_addresses(self):
        resolver = FakeResolver(
            {
                "A": ["8.8.8.8", "1.1.1.1"],
                "AAAA": ["2606:4700:4700::1111"],
            }
        )
        result = await preflight_public_hostname("Example.COM", resolver=resolver)

        self.assertEqual(result.normalized_hostname, "example.com")
        self.assertEqual(result.address_count, 3)
        self.assertFalse(hasattr(result, "addresses"))
        self.assertEqual({call["rdtype"] for call in resolver.calls}, {"A", "AAAA"})
        for call in resolver.calls:
            self.assertEqual(call["qname"], "example.com.")
            self.assertFalse(call["search"])
            self.assertFalse(call["raise_on_no_answer"])

    async def test_accepts_one_family_when_other_family_returns_nodata(self):
        resolver = FakeResolver({"A": ["8.8.4.4"], "AAAA": []})
        result = await preflight_public_hostname("example.com", resolver=resolver)
        self.assertEqual(result.address_count, 1)

    async def test_accepts_nodata_exception_for_one_family(self):
        resolver = FakeResolver(
            {"A": ["8.8.4.4"]},
            errors={"AAAA": dns.resolver.NoAnswer()},
        )
        result = await preflight_public_hostname("example.com", resolver=resolver)
        self.assertEqual(result.address_count, 1)

    async def test_rejects_when_both_families_return_no_addresses(self):
        resolver = FakeResolver({"A": [], "AAAA": []})
        with self.assertRaises(Api1DnsPreflightError) as raised:
            await preflight_public_hostname("example.com", resolver=resolver)
        self.assertEqual(raised.exception.reason_code, "dns_no_addresses")

    async def test_rejects_every_non_public_ipv4_category(self):
        prohibited = (
            "0.0.0.0",
            "10.0.0.1",
            "100.64.0.1",
            "127.0.0.1",
            "169.254.1.1",
            "172.16.0.1",
            "192.0.2.1",
            "192.168.1.1",
            "224.0.0.1",
            "240.0.0.1",
        )
        for address in prohibited:
            with self.subTest(address=address):
                resolver = FakeResolver({"A": [address], "AAAA": []})
                with self.assertRaises(Api1DnsPreflightError) as raised:
                    await preflight_public_hostname("example.com", resolver=resolver)
                self.assertEqual(raised.exception.reason_code, "non_public_address")

    async def test_rejects_every_non_public_ipv6_category(self):
        prohibited = (
            "::",
            "::1",
            "fc00::1",
            "fe80::1",
            "ff02::1",
            "2001:db8::1",
            "::ffff:8.8.8.8",
            "2002:0a00:0001::1",
            "2001:0000:4136:e378:8000:63bf:3fff:fdd2",
            "64:ff9b::a00:1",
            "64:ff9b:1::a00:1",
        )
        for address in prohibited:
            with self.subTest(address=address):
                resolver = FakeResolver({"A": [], "AAAA": [address]})
                with self.assertRaises(Api1DnsPreflightError) as raised:
                    await preflight_public_hostname("example.com", resolver=resolver)
                self.assertEqual(raised.exception.reason_code, "non_public_address")

    async def test_rejects_mixed_public_and_private_answers(self):
        resolver = FakeResolver(
            {"A": ["8.8.8.8", "10.10.10.10"], "AAAA": ["2606:4700:4700::1111"]}
        )
        with self.assertRaises(Api1DnsPreflightError) as raised:
            await preflight_public_hostname("example.com", resolver=resolver)
        self.assertEqual(raised.exception.reason_code, "non_public_address")

    async def test_inspects_every_record_in_each_answer_set(self):
        resolver = FakeResolver(
            {"A": ["8.8.8.8", "1.1.1.1", "127.0.0.1"], "AAAA": []}
        )
        with self.assertRaises(Api1DnsPreflightError) as raised:
            await preflight_public_hostname("example.com", resolver=resolver)
        self.assertEqual(raised.exception.reason_code, "non_public_address")

    async def test_rejects_dns_resolution_failure_even_if_other_family_is_public(self):
        resolver = FakeResolver(
            {"A": ["8.8.8.8"]},
            errors={"AAAA": dns.resolver.NoNameservers()},
        )
        with self.assertRaises(Api1DnsPreflightError) as raised:
            await preflight_public_hostname("example.com", resolver=resolver)
        self.assertEqual(raised.exception.reason_code, "dns_resolution_failed")

    async def test_rejects_nxdomain_and_timeout(self):
        for error, reason in (
            (dns.resolver.NXDOMAIN(), "dns_resolution_failed"),
            (dns.exception.Timeout(), "dns_resolution_failed"),
        ):
            with self.subTest(error=type(error).__name__):
                resolver = FakeResolver(errors={"A": error})
                with self.assertRaises(Api1DnsPreflightError) as raised:
                    await preflight_public_hostname("example.com", resolver=resolver)
                self.assertEqual(raised.exception.reason_code, reason)

    async def test_rejects_overall_resolution_timeout(self):
        resolver = FakeResolver(
            {"A": ["8.8.8.8"]},
            delays={"AAAA": 0.05},
        )
        with self.assertRaises(Api1DnsPreflightError) as raised:
            await preflight_public_hostname(
                "example.com",
                resolver=resolver,
                query_lifetime_seconds=0.1,
                overall_timeout_seconds=0.005,
            )
        self.assertEqual(raised.exception.reason_code, "dns_resolution_timeout")

    async def test_rejects_ip_literals_and_invalid_hostnames_before_dns(self):
        for hostname in (
            "127.0.0.1",
            "8.8.8.8",
            "::1",
            "example..com",
            "bad host.example",
            "example.com%",
        ):
            with self.subTest(hostname=hostname):
                resolver = FakeResolver({"A": ["8.8.8.8"], "AAAA": []})
                with self.assertRaises(Api1DnsPreflightError):
                    await preflight_public_hostname(hostname, resolver=resolver)
                self.assertEqual(resolver.calls, [])

    async def test_rejects_resolver_configuration_failure(self):
        from unittest.mock import patch

        with patch(
            "dns.asyncresolver.Resolver",
            side_effect=dns.resolver.NoResolverConfiguration(),
        ):
            with self.assertRaises(Api1DnsPreflightError) as raised:
                await preflight_public_hostname("example.com")
        self.assertEqual(raised.exception.reason_code, "dns_resolution_failed")

    async def test_rejects_non_positive_timeouts(self):
        resolver = FakeResolver({"A": ["8.8.8.8"], "AAAA": []})
        with self.assertRaises(ValueError):
            await preflight_public_hostname(
                "example.com", resolver=resolver, overall_timeout_seconds=0
            )


if __name__ == "__main__":
    unittest.main()
