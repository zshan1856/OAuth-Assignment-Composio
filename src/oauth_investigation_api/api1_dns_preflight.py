"""API 1 bounded DNS preflight and public-address policy.

This is an acceptance-time check only. Its observations are deliberately not
returned as connection addresses and do not authorize any later worker request.
The worker must independently resolve, validate, and pin every outbound hop.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import ipaddress
from typing import Any

import dns.asyncresolver
import dns.exception
import dns.resolver
import idna


DNS_QUERY_LIFETIME_SECONDS = 2.0
DNS_PREFLIGHT_TIMEOUT_SECONDS = 2.5
_IPV6_TRANSLATION_NETWORKS = (
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("64:ff9b:1::/48"),
)


class Api1DnsPreflightError(ValueError):
    """Sanitized, stable internal classification for API 1 DNS policy failures."""

    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code
        super().__init__("The supplied URL did not pass DNS address policy.")


@dataclass(frozen=True)
class DnsPreflightResult:
    """Non-sensitive result; resolved addresses are never exposed or retained."""

    normalized_hostname: str
    address_count: int


def _normalize_dns_hostname(hostname: str) -> str:
    """Validate and canonicalize a DNS hostname without accepting IP literals."""
    if not isinstance(hostname, str) or not hostname:
        raise Api1DnsPreflightError("invalid_hostname")
    if "%" in hostname or ":" in hostname or "[" in hostname or "]" in hostname:
        raise Api1DnsPreflightError("invalid_hostname")
    if hostname.endswith(".."):
        raise Api1DnsPreflightError("invalid_hostname")

    candidate = hostname[:-1] if hostname.endswith(".") else hostname
    if not candidate:
        raise Api1DnsPreflightError("invalid_hostname")

    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        pass
    else:
        raise Api1DnsPreflightError("ip_literal_not_permitted")

    try:
        normalized = idna.encode(
            candidate,
            uts46=True,
            std3_rules=True,
        ).decode("ascii").lower()
    except idna.IDNAError:
        raise Api1DnsPreflightError("invalid_hostname") from None

    if len(normalized) > 253:
        raise Api1DnsPreflightError("invalid_hostname")
    labels = normalized.split(".")
    if any(not label or len(label) > 63 for label in labels):
        raise Api1DnsPreflightError("invalid_hostname")
    return normalized


def _is_public_unicast(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Conservatively accept only globally routable unicast addresses."""
    if not address.is_global:
        return False
    if (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    ):
        return False

    if isinstance(address, ipaddress.IPv6Address):
        # Do not permit transition/mapped forms that can encode another address
        # family or route through mechanisms outside the direct policy check.
        if address.ipv4_mapped is not None:
            return False
        if address.sixtofour is not None or address.teredo is not None:
            return False
        if any(address in network for network in _IPV6_TRANSLATION_NETWORKS):
            return False
        if address.is_site_local:
            return False

    return True


async def _resolve_family(
    resolver: Any,
    absolute_hostname: str,
    record_type: str,
    query_lifetime_seconds: float,
) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
    """Resolve one family; NODATA is allowed, resolver failure is not."""
    try:
        answer = await resolver.resolve(
            absolute_hostname,
            record_type,
            lifetime=query_lifetime_seconds,
            search=False,
            raise_on_no_answer=False,
        )
    except dns.resolver.NoAnswer:
        return ()
    except (dns.exception.DNSException, OSError, TimeoutError):
        raise Api1DnsPreflightError("dns_resolution_failed") from None

    rrset = getattr(answer, "rrset", None)
    if rrset is None:
        return ()

    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    expected_version = 4 if record_type == "A" else 6
    for record in rrset:
        try:
            address = ipaddress.ip_address(record.address)
        except (AttributeError, ValueError):
            raise Api1DnsPreflightError("dns_resolution_failed") from None
        if address.version != expected_version:
            raise Api1DnsPreflightError("dns_resolution_failed")
        addresses.append(address)
    return tuple(addresses)


async def preflight_public_hostname(
    hostname: str,
    *,
    resolver: Any | None = None,
    query_lifetime_seconds: float = DNS_QUERY_LIFETIME_SECONDS,
    overall_timeout_seconds: float = DNS_PREFLIGHT_TIMEOUT_SECONDS,
) -> DnsPreflightResult:
    """Resolve A and AAAA records and reject any non-public or incomplete result.

    No DNS answer address is returned. The function must not be used as the
    worker's connection authorization or as a DNS-rebinding defense.
    """
    if query_lifetime_seconds <= 0 or overall_timeout_seconds <= 0:
        raise ValueError("DNS timeout values must be positive")

    normalized_hostname = _normalize_dns_hostname(hostname)
    absolute_hostname = f"{normalized_hostname}."

    try:
        active_resolver = (
            resolver
            if resolver is not None
            else dns.asyncresolver.Resolver(configure=True)
        )
    except (dns.exception.DNSException, OSError):
        raise Api1DnsPreflightError("dns_resolution_failed") from None

    try:
        results = await asyncio.wait_for(
            asyncio.gather(
                _resolve_family(
                    active_resolver,
                    absolute_hostname,
                    "A",
                    query_lifetime_seconds,
                ),
                _resolve_family(
                    active_resolver,
                    absolute_hostname,
                    "AAAA",
                    query_lifetime_seconds,
                ),
                return_exceptions=True,
            ),
            timeout=overall_timeout_seconds,
        )
    except asyncio.TimeoutError:
        raise Api1DnsPreflightError("dns_resolution_timeout") from None

    # Wait for both bounded queries to settle, then fail closed if either
    # family failed. return_exceptions=True prevents an orphaned sibling query.
    for result in results:
        if isinstance(result, BaseException):
            if isinstance(result, Api1DnsPreflightError):
                raise result
            if isinstance(result, asyncio.CancelledError):
                raise result
            raise Api1DnsPreflightError("dns_resolution_failed") from None

    ipv4, ipv6 = results
    answers = (*ipv4, *ipv6)
    if not answers:
        raise Api1DnsPreflightError("dns_no_addresses")

    # Inspect every returned record. A single prohibited address invalidates
    # the entire hostname, including mixed public/private answer sets.
    if any(not _is_public_unicast(address) for address in answers):
        raise Api1DnsPreflightError("non_public_address")

    return DnsPreflightResult(
        normalized_hostname=normalized_hostname,
        address_count=len(answers),
    )
