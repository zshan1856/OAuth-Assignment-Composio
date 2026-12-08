# API 1.3 — DNS Preflight and Address Policy

Status: **Implementation added; CI validation pending.**

## Purpose

Implement the approved API 1 request-time DNS/address-policy preflight for explicitly supplied HTTPS URLs. This is a bounded acceptance check only. It is not a connection authorization, DNS-rebinding defense, or substitute for the worker's independent validation.

## Included

- Uses the pinned asynchronous resolver dependency `dnspython==2.8.0`.
- Resolves absolute DNS names (trailing root dot; resolver search suffixes disabled).
- Resolves A and AAAA records concurrently.
- Default per-query resolver lifetime: 2.0 seconds.
- Default total A+AAAA preflight deadline: 2.5 seconds.
- Allows a NODATA response for one address family if the other family provides at least one valid address.
- Rejects when both families return no addresses.
- Rejects NXDOMAIN, SERVFAIL/no-nameserver conditions, resolver failures and timeouts. A failure in either family fails the preflight even if the other family returned a public address.
- Inspects every returned IPv4 and IPv6 address. A single non-public answer rejects the hostname, including mixed public/private answer sets.
- Accepts only globally routable unicast addresses; explicitly rejects private, loopback, link-local, multicast, reserved, unspecified and other non-global addresses.
- Explicitly rejects IPv4-mapped IPv6, 6to4, Teredo, and the well-known/local-use NAT64 translation prefixes.
- Returns only the normalized hostname and the number of accepted records. It does not return or persist resolved IP addresses.
- Uses synthetic resolver fixtures in tests. No public DNS query or outbound network request is made by the test suite.

## Failure handling

`Api1DnsPreflightError` carries an internal reason code for controlled mapping and tests. When integrated into API 1, every DNS/address-policy failure must map to the existing shared public error envelope:

- HTTP 422
- `code: validation_error`
- `details: null`
- `retryable: false`

Do not expose the internal reason code, DNS answers, private addresses, resolver names, internal network details, or raw resolver exceptions to the caller or logs. The shared error registry and API 1 contract remain authoritative.

## Critical security boundary

**A successful API preflight does not authorize a later worker connection.**

DNS can change between API acceptance and worker execution. Therefore:

1. The API preflight is used only to decide whether the request may be accepted.
2. The worker must independently resolve the hostname immediately before each outbound connection.
3. The worker must inspect every A/AAAA answer again and reject any prohibited or mixed answer set.
4. The worker transport must connect to an address from that same validated resolution decision while retaining the original hostname for TLS SNI, certificate verification and the HTTP Host header.
5. The transport must not perform an unchecked second DNS resolution between validation and connection. If connection pinning cannot be guaranteed, fail closed.
6. Each redirect target is a new destination and must undergo the full URL and DNS policy before the redirect is followed.

No API preflight result, address count, resolver cache entry or earlier DNS answer may be reused as worker authorization.

## Deliberate boundaries

- The API 1 HTTP route is not yet registered; this increment provides the bounded DNS preflight primitive and its tests. The route must call it after API 1.2 syntax classification and before creating the investigation/run transaction.
- No worker resolver, HTTP transport, connection pinning, redirect processing, Playwright interception, or network-level egress policy is implemented here.
- No retry/re-resolution loop is introduced at the API layer.
- No DNS answers are stored in PostgreSQL, events, logs or API responses.
- No API response, error registry, table, column, migration, callable function, endpoint, event, stage, guide property or event-envelope change.
- No shared Supabase access, Railway configuration, secrets, deployment or production network changes.

## Validation coverage

The synthetic test suite covers public IPv4/IPv6, NODATA in one family, no addresses, each prohibited address class, IPv6 transition/translation ranges, mixed public/private answers, multiple records where only a later record is prohibited, resolver failure in one family, NXDOMAIN, resolver timeout, overall deadline, IP-literal/invalid hostname rejection before DNS, and invalid timeout configuration.
