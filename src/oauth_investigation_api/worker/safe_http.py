"""Fail-closed HTTPS fetcher with per-connection DNS validation and IP pinning.

The custom aiohttp resolver validates every A/AAAA answer and returns only
those numeric addresses to TCPConnector. aiohttp then connects to those
numeric addresses while keeping the request URL hostname for TLS SNI,
certificate verification, and the HTTP Host header.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import ipaddress
import math
import socket
from typing import Any, Callable
from urllib.parse import parse_qsl, urljoin, urlsplit

import aiohttp
import dns.asyncresolver
import dns.exception
import dns.resolver

from ..api1_input_classification import classify_application_input
from ..network_policy import is_public_unicast_address, normalize_dns_hostname


DNS_QUERY_LIFETIME_SECONDS = 2.0
DNS_RESOLUTION_DEADLINE_SECONDS = 2.5
PER_REQUEST_TIMEOUT_SECONDS = 15.0
SOURCE_FETCH_BUDGET_SECONDS = 60.0
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 5
_SENSITIVE_REDIRECT_QUERY_KEYS = frozenset({
    "access_token", "refresh_token", "id_token", "token", "code",
    "client_secret", "secret", "password", "api_key", "apikey",
    "authorization", "signature", "sig", "key", "access_key",
    "state", "nonce", "assertion", "jwt",
})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_SAFE_RESPONSE_HEADERS = frozenset(
    {"content-type", "content-length", "content-encoding", "last-modified", "etag"}
)


class WorkerFetchError(RuntimeError):
    """Stable, non-sensitive worker fetch failure; never embeds network details."""

    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code
        super().__init__("The outbound source request could not be completed safely.")


class SourceFetchBudget:
    """Shared wall-clock budget for every URL fetched in one source-fetch stage."""

    def __init__(self, total_seconds: float = SOURCE_FETCH_BUDGET_SECONDS) -> None:
        if (
            not math.isfinite(total_seconds)
            or total_seconds <= 0
            or total_seconds > SOURCE_FETCH_BUDGET_SECONDS
        ):
            raise ValueError("Source-fetch budget must be between zero and the approved maximum.")
        self.total_seconds = total_seconds
        self._deadline: float | None = None

    def remaining(self) -> float:
        loop = asyncio.get_running_loop()
        if self._deadline is None:
            self._deadline = loop.time() + self.total_seconds
        return max(0.0, self._deadline - loop.time())


@dataclass(frozen=True)
class WorkerFetchResult:
    """Bounded response data. Header values are restricted to a safe allowlist."""

    requested_url: str
    final_url: str
    status_code: int
    headers: dict[str, str]
    body: bytes
    redirects_followed: int


class PinnedPublicResolver(aiohttp.abc.AbstractResolver):
    """Resolve and validate A/AAAA records, then hand numeric pins to aiohttp.

    This resolver is intentionally uncached. Each TCP connection causes a new
    A+AAAA resolution decision. Every answer is checked, including answers from
    the family not ultimately selected by the connector.
    """

    def __init__(
        self,
        *,
        resolver_factory: Callable[..., Any] = dns.asyncresolver.Resolver,
        query_lifetime_seconds: float = DNS_QUERY_LIFETIME_SECONDS,
        resolution_deadline_seconds: float = DNS_RESOLUTION_DEADLINE_SECONDS,
    ) -> None:
        if (
            not math.isfinite(query_lifetime_seconds)
            or query_lifetime_seconds <= 0
            or query_lifetime_seconds > DNS_QUERY_LIFETIME_SECONDS
            or not math.isfinite(resolution_deadline_seconds)
            or resolution_deadline_seconds <= 0
            or resolution_deadline_seconds > DNS_RESOLUTION_DEADLINE_SECONDS
        ):
            raise ValueError("DNS timeout values exceed the approved bounds.")
        self._resolver_factory = resolver_factory
        self._query_lifetime_seconds = query_lifetime_seconds
        self._resolution_deadline_seconds = resolution_deadline_seconds
        self._closed = False

    async def _resolve_family(
        self,
        resolver: Any,
        absolute_hostname: str,
        record_type: str,
    ) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
        try:
            answer = await resolver.resolve(
                absolute_hostname,
                record_type,
                lifetime=self._query_lifetime_seconds,
                search=False,
                raise_on_no_answer=False,
            )
        except dns.resolver.NoAnswer:
            return ()
        except (dns.exception.DNSException, OSError, TimeoutError):
            raise WorkerFetchError("dns_resolution_failed") from None

        rrset = getattr(answer, "rrset", None)
        if rrset is None:
            return ()

        expected_version = 4 if record_type == "A" else 6
        addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
        for record in rrset:
            try:
                address = ipaddress.ip_address(record.address)
            except (AttributeError, ValueError):
                raise WorkerFetchError("dns_resolution_failed") from None
            if address.version != expected_version:
                raise WorkerFetchError("dns_resolution_failed")
            addresses.append(address)
        return tuple(addresses)

    async def resolve(
        self,
        host: str,
        port: int = 443,
        family: int = socket.AF_UNSPEC,
    ) -> list[dict[str, Any]]:
        if self._closed:
            raise WorkerFetchError("resolver_closed")
        if port != 443:
            raise WorkerFetchError("destination_rejected")
        try:
            normalized_hostname = normalize_dns_hostname(host)
        except ValueError:
            raise WorkerFetchError("destination_rejected") from None

        try:
            resolver = self._resolver_factory(configure=True)
        except Exception:
            raise WorkerFetchError("dns_resolution_failed") from None

        absolute_hostname = f"{normalized_hostname}."
        try:
            results = await asyncio.wait_for(
                asyncio.gather(
                    self._resolve_family(resolver, absolute_hostname, "A"),
                    self._resolve_family(resolver, absolute_hostname, "AAAA"),
                    return_exceptions=True,
                ),
                timeout=self._resolution_deadline_seconds,
            )
        except asyncio.TimeoutError:
            raise WorkerFetchError("dns_resolution_timeout") from None

        for result in results:
            if isinstance(result, BaseException):
                if isinstance(result, asyncio.CancelledError):
                    raise result
                if isinstance(result, WorkerFetchError):
                    raise result
                raise WorkerFetchError("dns_resolution_failed") from None

        ipv4, ipv6 = results
        all_addresses = (*ipv4, *ipv6)
        if not all_addresses:
            raise WorkerFetchError("dns_no_addresses")
        if any(not is_public_unicast_address(address) for address in all_addresses):
            raise WorkerFetchError("non_public_address")

        if family == socket.AF_INET:
            selected = ipv4
        elif family == socket.AF_INET6:
            selected = ipv6
        elif family in (socket.AF_UNSPEC, 0):
            selected = all_addresses
        else:
            raise WorkerFetchError("unsupported_address_family")

        # Numeric host entries mean the connector does not perform another DNS
        # lookup. The original hostname remains in the URL/connection key and
        # therefore remains the TLS verification/SNI and HTTP Host identity.
        return [
            {
                "hostname": host,
                "host": str(address),
                "port": port,
                "family": socket.AF_INET if address.version == 4 else socket.AF_INET6,
                "proto": socket.IPPROTO_TCP,
                "flags": socket.AI_NUMERICHOST,
            }
            for address in selected
        ]

    async def close(self) -> None:
        self._closed = True


def _normalize_https_target(value: str) -> str:
    try:
        classification = classify_application_input(value)
    except ValueError:
        raise WorkerFetchError("destination_rejected") from None
    if classification.kind != "url" or not classification.normalized_url:
        raise WorkerFetchError("destination_rejected")
    return classification.normalized_url


def _normalize_redirect_target(
    current_url: str,
    location: str,
    allowed_redirect_hosts: frozenset[str] | None,
    *,
    reject_sensitive_query: bool = False,
) -> str:
    """Normalize a redirect and enforce any caller-supplied host boundary before fetch."""
    try:
        redirect_target = urljoin(current_url, location)
    except ValueError:
        raise WorkerFetchError("destination_rejected") from None
    normalized_target = _normalize_https_target(redirect_target)
    if allowed_redirect_hosts is not None:
        redirect_host = (urlsplit(normalized_target).hostname or "").lower().rstrip(".")
        if redirect_host not in allowed_redirect_hosts:
            raise WorkerFetchError("redirect_host_not_allowed")
    if reject_sensitive_query and any(
        key.strip().casefold() in _SENSITIVE_REDIRECT_QUERY_KEYS
        for key, _ in parse_qsl(urlsplit(normalized_target).query, keep_blank_values=True)
    ):
        raise WorkerFetchError("redirect_sensitive_query_rejected")
    return normalized_target


def _safe_headers(headers: Any) -> dict[str, str]:
    return {
        name.lower(): value
        for name, value in headers.items()
        if name.lower() in _SAFE_RESPONSE_HEADERS
    }


async def fetch_https_url(
    url: str,
    *,
    budget: SourceFetchBudget,
    resolver_factory: Callable[..., Any] = dns.asyncresolver.Resolver,
    per_request_timeout_seconds: float = PER_REQUEST_TIMEOUT_SECONDS,
    max_response_bytes: int = MAX_RESPONSE_BYTES,
    max_redirects: int = MAX_REDIRECTS,
    allowed_redirect_hosts: frozenset[str] | set[str] | None = None,
    reject_sensitive_redirect_queries: bool = False,
) -> WorkerFetchResult:
    """Fetch an explicit HTTPS URL with a fresh validated pin for every hop.

    Automatic redirects, environment proxies, cookies, caller-supplied
    credentials, DNS caching, connection reuse and response decompression are
    disabled. Each redirect is normalized and independently resolved by the
    custom connector resolver before its new TCP connection. Callers may opt
    into rejecting sensitive query keys on redirect targets. The caller must
    reuse one SourceFetchBudget for all URLs in the same source-fetch stage.
    """
    if (
        not math.isfinite(per_request_timeout_seconds)
        or per_request_timeout_seconds <= 0
        or per_request_timeout_seconds > PER_REQUEST_TIMEOUT_SECONDS
        or max_response_bytes <= 0
        or max_response_bytes > MAX_RESPONSE_BYTES
        or max_redirects < 0
        or max_redirects > MAX_REDIRECTS
        or not isinstance(reject_sensitive_redirect_queries, bool)
    ):
        raise ValueError("Fetch limits exceed the approved bounds.")

    if not isinstance(budget, SourceFetchBudget):
        raise ValueError("A shared SourceFetchBudget is required.")
    if budget.remaining() <= 0:
        raise WorkerFetchError("source_fetch_budget_exceeded")

    requested_url = _normalize_https_target(url)
    redirect_host_allowlist: frozenset[str] | None = None
    if allowed_redirect_hosts is not None:
        try:
            redirect_host_allowlist = frozenset(
                normalize_dns_hostname(host) for host in allowed_redirect_hosts
            )
        except (TypeError, ValueError):
            raise ValueError("Allowed redirect hosts must be valid DNS hostnames.") from None
        if not redirect_host_allowlist:
            raise ValueError("Allowed redirect hosts cannot be empty.")
        initial_host = (urlsplit(requested_url).hostname or "").lower().rstrip(".")
        if initial_host not in redirect_host_allowlist:
            raise WorkerFetchError("redirect_host_not_allowed")
    current_url = requested_url
    resolver = PinnedPublicResolver(resolver_factory=resolver_factory)
    connector = aiohttp.TCPConnector(
        resolver=resolver,
        use_dns_cache=False,
        force_close=True,
        ssl=True,
        family=socket.AF_UNSPEC,
        limit=1,
        limit_per_host=1,
    )
    timeout = aiohttp.ClientTimeout(total=None)
    redirects_followed = 0
    try:
        async with aiohttp.ClientSession(
            connector=connector,
            timeout=timeout,
            trust_env=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            auto_decompress=False,
            headers={"Accept-Encoding": "identity"},
        ) as session:
            while True:
                remaining = budget.remaining()
                if remaining <= 0:
                    raise WorkerFetchError("source_fetch_budget_exceeded")
                hop_timeout = min(per_request_timeout_seconds, remaining)
                request_timeout = aiohttp.ClientTimeout(
                    total=hop_timeout,
                    connect=hop_timeout,
                    sock_connect=hop_timeout,
                    sock_read=hop_timeout,
                )
                try:
                    async with asyncio.timeout(hop_timeout):
                        async with session.get(
                            current_url,
                            allow_redirects=False,
                            timeout=request_timeout,
                        ) as response:
                            location = response.headers.get("Location")
                            if response.status in _REDIRECT_STATUSES and location:
                                if redirects_followed >= max_redirects:
                                    raise WorkerFetchError("redirect_limit_exceeded")
                                # Normalize and enforce the optional host boundary before
                                # the next request can contact the redirect destination.
                                current_url = _normalize_redirect_target(
                                    current_url,
                                    location,
                                    redirect_host_allowlist,
                                    reject_sensitive_query=reject_sensitive_redirect_queries,
                                )
                                redirects_followed += 1
                                continue

                            content_encoding = response.headers.get("Content-Encoding", "identity")
                            if content_encoding.strip().lower() not in ("", "identity"):
                                raise WorkerFetchError("unsupported_content_encoding")

                            content_length = response.headers.get("Content-Length")
                            if content_length is not None:
                                try:
                                    declared_length = int(content_length)
                                except ValueError:
                                    raise WorkerFetchError("invalid_response") from None
                                if declared_length < 0:
                                    raise WorkerFetchError("invalid_response")
                                if declared_length > max_response_bytes:
                                    raise WorkerFetchError("response_too_large")

                            body = bytearray()
                            async for chunk in response.content.iter_chunked(64 * 1024):
                                if len(body) + len(chunk) > max_response_bytes:
                                    raise WorkerFetchError("response_too_large")
                                body.extend(chunk)

                            return WorkerFetchResult(
                                requested_url=requested_url,
                                final_url=current_url,
                                status_code=response.status,
                                headers=_safe_headers(response.headers),
                                body=bytes(body),
                                redirects_followed=redirects_followed,
                            )
                except TimeoutError:
                    if budget.remaining() <= 0:
                        raise WorkerFetchError("source_fetch_budget_exceeded") from None
                    raise WorkerFetchError("request_timeout") from None
                except WorkerFetchError:
                    raise
                except (aiohttp.ClientError, OSError):
                    raise WorkerFetchError("outbound_request_failed") from None
    except TimeoutError:
        raise WorkerFetchError("source_fetch_budget_exceeded") from None
    finally:
        # ClientSession owns and closes its connector. If construction failed
        # before entering the session context, explicitly close the resolver.
        if not connector.closed:
            await connector.close()
        await resolver.close()
