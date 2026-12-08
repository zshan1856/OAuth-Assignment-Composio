# API 1.2 — Application-name versus URL classification

Status: **Implemented as a bounded syntax-only increment; CI validation pending.**

## Included

- A dedicated classifier distinguishes ordinary application-name input from explicitly schemed URL input.
- Scheme-less values such as `example.com`, `www.example.com/path`, and bare `host:port` text remain application names; they are not fetched as URLs.
- Explicit HTTPS URLs are parsed and normalized for fetch use:
  - scheme and hostname are lowercase;
  - Unicode hostnames are converted using the pinned `idna` package with IDNA 2008 and UTS #46 processing;
  - explicit default port 443 is removed;
  - an empty path is normalized to `/`;
  - URL fragments are removed;
  - path and query are preserved.
- Known non-HTTPS URI schemes (including HTTP, FTP, file, JavaScript, data, gopher and mailto) and other explicit `scheme://` forms are rejected. Ordinary colon-bearing application names such as `Salesforce: CRM` remain names.
- Rejects malformed/ambiguous URL syntax, user information, IPv4/IPv6 literals (including numeric shorthand forms), non-default or malformed ports, percent-encoded hostnames, invalid DNS labels, whitespace/control characters, backslashes and malformed percent escapes.
- The Pydantic request model invokes classification during validation and exposes the classification result separately.
- The exact submitted `application_input` remains unchanged for `submitted_input` traceability. The normalized URL is separate and can be persisted as `submitted_url` by the later API route.
- Tests are syntax-only and make no DNS, network, database or provider calls.

## Deliberate boundaries

- No DNS resolution or address-policy decision is performed here.
- No outbound HTTP request, redirect handling, connection pinning, browser request interception or network egress configuration is performed here.
- A syntactically valid public-looking hostname is not thereby considered safe to connect to. API 1.3 must perform bounded DNS/address-policy preflight, and the worker must independently repeat DNS validation and pin the connection immediately before every outbound connection.
- No API 1 route, idempotency header handling, database repository, investigation/run write or response replay is added.
- No schema, migration, table, column, function, endpoint, event, stage or guide-property changes.
- No shared Supabase, Railway, secret, deployment or production configuration changes.

## Normalization notes

- The URL's query string is retained because it may be part of the requested source URL, but it must never be written to logs.
- Fragments are removed because they are not sent in HTTP requests.
- A single terminal DNS root dot is retained; multiple terminal dots are rejected.
- The `idna==3.21` dependency is pinned directly; Python's built-in codec is not used because it implements the older IDNA 2003 specification.
- This module's output is a parsing result only, not an authorization token or permission for the worker to connect.
