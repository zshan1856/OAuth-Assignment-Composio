# Worker DNS Validation and Connection Pinning

Status: **Implementation added; PostgreSQL 17 CI validation passed (Run #131).**

## Scope

This increment adds a reusable worker-side HTTPS fetch transport. It does not start the worker queue consumer or enable production outbound fetching. The existing worker entry point continues to fail closed until the lease-fenced consumer and stage orchestration are implemented.

## Shared destination policy

- API 1 acceptance-time DNS preflight and worker connection-time validation now use the same shared hostname normalization and public-unicast address policy in `network_policy.py`.
- Worker resolution is independent of the API preflight. No API DNS result, cached address, or address count is passed into the worker.
- Explicit HTTPS URL classification is reused. Scheme-less names, non-HTTPS schemes, IP literals, user information, non-default ports, malformed hosts and invalid URL authorities are rejected before a connection attempt.

## Connection-time DNS validation and pinning

- `PinnedPublicResolver` implements aiohttp's custom resolver contract.
- Immediately before a new TCP connection, it creates a fresh dnspython resolver and resolves absolute A and AAAA names concurrently.
- Each query is bounded to 2.0 seconds and the combined resolution decision to 2.5 seconds.
- NODATA in one family is allowed only when the other family supplies at least one address. Resolver failure in either family, NXDOMAIN, timeout or no addresses fails closed.
- Every returned A and AAAA record is inspected. Any prohibited, non-global, mixed public/private, IPv4-mapped, 6to4, Teredo or configured NAT64 translation answer blocks the entire hostname.
- Only after every answer passes policy are numeric IP socket targets returned to the connector. The connector connects to those numeric addresses; it does not perform another hostname lookup between validation and connection.
- aiohttp DNS caching is disabled and `force_close=True` prevents connection reuse. Every new connection and every redirect hop therefore obtains a fresh DNS decision.
- The request URL retains the original hostname. TLS verification remains enabled (`ssl=True`); the HTTP client uses the URL hostname for TLS identity and the Host header while the resolver supplies only numeric socket destinations.
- If the resolver fails or the transport cannot establish a validated numeric destination, the request fails closed.

## Redirects and HTTP behavior

- Automatic redirects are disabled. The fetcher handles only 301, 302, 303, 307 and 308 responses itself.
- At most five redirects are followed.
- Every redirect target is resolved relative to the previous URL, then reclassified from the beginning. HTTPS downgrade, IP literals, userinfo, malformed authorities and non-default ports are rejected before the next request.
- Each followed redirect opens a new connection and triggers a new A+AAAA validation. A same-host redirect is also re-resolved, so DNS changes between hops are detected.
- Environment proxies are disabled (`trust_env=False`); no proxy setting is accepted. Cookie persistence is disabled and no caller-supplied Authorization/Cookie headers are forwarded.
- Response decompression is disabled and non-identity Content-Encoding is rejected. Content-Length is checked early where present, and streamed bytes are capped while reading.
- Approved fetch limits are enforced as hard upper bounds: 15 seconds per request, 60 seconds cumulative across the source-fetch stage, and 10 MiB maximum response body. The caller creates one `SourceFetchBudget` at stage start and reuses that same object for every URL, including redirects.
- Only a safe response-header allowlist is returned; Set-Cookie, Server and other headers are not copied into the result.
- The transport returns bounded response bytes and selected metadata only. It does not execute content, interpret HTML, extract evidence, or decide the accepted content-type catalogue. The future stage must classify supported content types before parsing and use existing retrieval outcomes for unsupported/inaccessible content.

## Explicit boundaries

Not implemented in this increment:
- Queue claiming, lease renewal, stage orchestration, event writes or integration into a live worker loop.
- Playwright/browser navigations, subresources, popups, downloads or browser redirect interception.
- OS/container/Railway network-level egress firewall rules. Application-level DNS pinning does not replace network isolation.
- Composio/provider API calls, remote production tests, shared Supabase changes, Railway configuration, secrets or deployment.
- New database tables, columns, functions, endpoints, event types, event-envelope fields, stages or guide properties.

Browser egress remains a separate required security increment. Until browser-level and network-level controls exist, this fetcher must not be described as protecting Playwright or every worker-originated network request.

## Tests

The synthetic test suite covers:
- Fresh A+AAAA DNS resolution for each connection request.
- Numeric IP pin handoff through the aiohttp connector with DNS cache disabled.
- NODATA in one family, no answers, resolver failures, DNS timeout and invalid hostnames.
- Mixed/public-private answers, prohibited IPv6 translation addresses and address-family filtering.
- Redirect revalidation, same-host DNS rebinding, HTTPS downgrade, IP-literal/non-default-port targets and the five-redirect limit.
- Shared cumulative `SourceFetchBudget` behavior across multiple URLs and hard upper bounds on configurable limits.
- Declared and streamed response-size caps, content-encoding rejection, safe response-header projection, no proxy/cookie behavior and request timeout mapping.
- GitHub Actions Run #131 passed on the final PR head `982928ecccf83b7282b6cd5c14f88357dbb052ca`: all 95 Python tests passed, together with the PostgreSQL 17 migration/security, SQL smoke, concurrency, rollback and baseline-restoration checks.
- No test makes a public DNS query or outbound HTTP request. The connector integration test exercises resolver handoff only; it does not perform a live TLS handshake or prove the production network path.

## Dependency

- Adds pinned `aiohttp==3.14.5` for its custom resolver/TCP connector interface.
- PyPI lists aiohttp 3.14.5 as supporting Python 3.10 and later, including Python 3.13. See the [PyPI release metadata](https://pypi.org/project/aiohttp/3.14.5/).
- aiohttp documents custom resolvers, disabled DNS caching and TLS verification behavior in its [client reference](https://docs.aiohttp.org/en/stable/client_reference.html) and [advanced client usage](https://docs.aiohttp.org/en/stable/client_advanced.html).
