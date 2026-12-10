> **Security amendment — API 1 (2026-12-09):** This document is subject to and MUST be read with [the Anonymous Capability Access Contract](anonymous_capability_access_contract.md). That contract supersedes any earlier statement here that describes this operation as public, unauthenticated, globally readable, or lacking user/workspace isolation. API 1 now requires the workspace management bearer capability in Authorization; the browser-generated token hash is stored on the investigation and is included in idempotency scope. The API 1 request body and creation response snapshot remain unchanged; no raw token is returned or persisted. The security amendment changes authorization requirements only; preserve this document's request/response validation and domain-specific rules unless the capability contract explicitly states otherwise.

---

# API 1 — Application identity resolution contract

Status: **Approved API 1 application-identity and URL/input/SSRF contract.** Migration 005 adds the narrow generated-ID INSERT grants required by this contract. The migration and API 1 smoke test passed in disposable PostgreSQL 17 CI (Run #45); the earlier consolidated documentation revision passed PostgreSQL 17 CI Run #78, and the cross-contract revision at commit `7b90c35d2ee11319f703b9acf35cddd92a3e2b7d` passed PostgreSQL 17 CI Run #83. Later wording-only documentation updates did not change SQL or application code; no shared Supabase database was changed. The URL/input/SSRF policy was explicitly approved on 2026-12-07. PR #19 adds a reusable worker HTTPS fetch transport with DNS validation and numeric IP pinning. Wiring it into stage execution, Playwright/browser egress, network-level egress controls and the full adversarial release test matrix remain outstanding; no shared Supabase database was changed.

## Decision

API 1 creates an investigation and its initial queued run before canonical application identity is known. Its successful response MUST return `application_id: null` until the existing `application_resolution` stage has established and linked a canonical application.

API 1 MUST NOT create a provisional row in `private.oauth_applications`. The API role has no application INSERT privilege and no investigation `application_id` UPDATE privilege. The worker owns canonical application creation/reuse and the investigation link.

No table, column, callable `oauth_*` function, endpoint, event type, or investigation stage is added.

## API 1 request and response

The request contract was updated on 2026-12-11 under the user's approved frozen application-submission decision:

- `application_name`: required application/product name (1–2,048 characters).
- `official_website_url`: required claimed official product homepage (1–2,048 characters); must be an explicit HTTPS URL.
- `scenario_description`: optional scenario context (up to 4,000 characters).
- `Idempotency-Key`: required request idempotency key.

The response retains the frozen fields: `investigation_id`, `application_id`, `run_id`, `trace_id`, `investigation_status`, `run_number`, and `created_at`.

For a newly created investigation, `application_id` is explicitly JSON null. It is not omitted, represented by an empty string, or populated with a guessed/provisional UUID.

The investigation stores the exact `application_name` in `submitted_input`. The normalized HTTPS homepage URL is stored in `submitted_url`. The exact user-submitted homepage string is retained in `scenario_input.submission_metadata.official_website_url_original`; optional scenario text is mapped to the existing Guide scenario `description` key in `scenario_input`. This preserves URL provenance without adding a database column. The normalized `submitted_url` is the fetch target; the original URL is never substituted as a trust decision.

## Approved input, URL normalization and SSRF policy

Status: **approved by the user on 2026-12-07**. This section freezes API 1 request validation and the outbound-fetch security requirements. PR #19 implements a reusable worker HTTPS transport for a portion of these controls; it is not yet wired into a live worker stage and does not cover browser or network-level egress.

### Input classification and limits

- `application_name` is required, must not be blank after trimming, and is limited to 2,048 characters. Preserve the exact submitted value in `submitted_input`.
- `scenario_description` is optional and limited to 4,000 characters.
- The complete API 1 JSON request body is limited to 8 KiB. Reject oversized bodies before parsing/processing.
- `official_website_url` is a separate required field. It must be an explicitly schemed HTTPS URL and is parsed using the existing URL policy below. A scheme-less hostname is not accepted as the homepage URL.
- Explicit `https://` is the only accepted fetchable scheme. Explicit `http://` is rejected; do not silently upgrade it.
- Reject all other schemes, including `file:`, `ftp:`, `javascript:`, `data:`, and `gopher:`.
- Reject malformed/ambiguous URLs, URLs containing username/password user information, and IP-literal hosts (IPv4 or IPv6), including otherwise public IP literals.
- Permit only the default HTTPS port 443. Reject non-standard ports.
- Normalize the hostname for comparison using lowercase and IDNA processing; normalize the URL for fetch use without changing the original submitted input. Remove the fragment from the fetch URL because it is not sent in HTTP requests. Do not log full query strings.
- Store the parsed/normalized HTTPS URL in `submitted_url`. Store the exact original homepage string in `scenario_input.submission_metadata.official_website_url_original`; keep `submitted_input` as the exact application name.

### DNS and address policy

Before every outbound connection, resolve the hostname and inspect every returned IPv4 and IPv6 address. Reject the hostname if any answer is loopback, private, link-local, multicast, reserved, unspecified, or otherwise non-public. Reject resolution failures and ambiguous/mixed public-private answers. Do not allow IP-literal hosts as an alternate path around DNS checks.

DNS validation alone is insufficient. To prevent DNS rebinding, the HTTP transport must connect to a validated address from the same resolution decision while retaining the original hostname for TLS SNI, certificate verification, and the HTTP Host header. It must not perform an unchecked second DNS resolution between validation and connection. If the selected HTTP transport cannot enforce this property, the fetch must fail closed. PR #19 implements this for the reusable aiohttp worker HTTPS transport by returning only validated numeric socket destinations, disabling connector DNS caching, and forcing a new connection for each request/redirect hop. The transport is not yet called by a live stage.

### Redirects and browser egress

- Follow at most five redirects.
- Validate each redirect target from the beginning, including scheme, hostname, port, DNS answers, and address policy, before following it.
- Reject HTTPS-to-HTTP downgrade redirects and redirects to IP literals or prohibited addresses.
- Apply the same destination policy to every browser-originated request, including navigations, redirects, subresources, popups, downloads, and subsequent navigations.
- Playwright request interception alone is not sufficient if the browser/network stack can independently resolve or connect to a destination. The runtime must also enforce network-level egress restrictions so private, loopback, link-local, reserved, and metadata-service destinations cannot be reached if application-level validation is bypassed.
- If the browser runtime cannot guarantee the same controls for a request, block that request rather than allowing it.

### Fetch budgets and content handling

- Per-request timeout: 15 seconds.
- Maximum cumulative source-fetch budget: 60 seconds.
- Maximum response body: 10 MiB; stop reading and classify oversized responses without buffering the full body.
- Accept only explicitly supported web/document content types needed by the investigation pipeline. Unsupported, executable, or unrecognized binary content is not executed; classify it as unsupported/inaccessible using existing retrieval outcomes.
- Do not forward user-supplied cookies, authorization headers, credentials, or other sensitive headers to discovered destinations.

### Public errors and observability

- Invalid input, unsupported schemes, malformed URLs, and URL-policy rejections return HTTP 422 with stable code `validation_error` through the shared sanitized error envelope. The complete approved code catalogue and endpoint matrix are in `docs/error_registry_http_status_matrix.md`.
- Remote retrieval failures/timeouts after a valid request are represented by the existing investigation/source retrieval outcomes, not by exposing internal network details in the API response.
- Logs may record the request/correlation ID, normalized hostname, and policy outcome. Never log URL user information, full query strings, authorization headers, cookies, secrets, resolved private addresses, or raw transport exception details.
- Public errors must not disclose DNS answers, internal IP addresses, network topology, provider secrets, or connection internals.

### Architecture and persistence boundary

This policy introduces no table, column, callable database function, public endpoint, event type, investigation stage, or event-envelope field. The existing `submitted_input`, `submitted_url` and `scenario_input` JSONB fields are sufficient; no database column is added. FastAPI validates request shape and URL syntax. The worker's reusable HTTPS fetch transport now implements connection-time DNS validation and IP pinning, but it is not yet wired into a live stage. Playwright/browser and network-level egress controls remain outstanding. Canonical identity remains the responsibility of the existing `application_resolution` stage. No provisional canonical application is created.

### Required implementation tests

Before enabling outbound fetching, tests must cover at least: name versus URL classification; exact length/body boundaries; malformed URLs; all prohibited schemes; user information; IPv4/IPv6 literals; public and prohibited DNS answers; mixed DNS answers; DNS rebinding/connection pinning; redirect count and per-hop validation; HTTPS downgrade; non-standard ports; redirects to private/metadata destinations; browser subresource/pop-up/download egress; timeout and cumulative budget; response-size enforcement; unsupported content types; and redaction of query strings, credentials, private addresses, and transport details. PR #19 adds synthetic tests for the worker resolver, connector handoff, redirect revalidation/rebinding, timeouts, cumulative budget, and response-size controls. Those tests do not perform a live TLS handshake or outbound network request. Browser egress, network-level controls, supported content-type classification, full sensitive-data redaction, and the remaining end-to-end/adversarial cases are still release-gate work. Approval of this contract is not evidence that those outstanding tests have passed.

## API 1 idempotency

Creation, initial run insertion, and the exact response snapshot are one database transaction.

- Same `Idempotency-Key` and same canonical request hash: replay the exact persisted response, including `application_id: null`, even if the worker has resolved the application since the original request.
- Same key and different request hash: HTTP 409.
- Concurrent submissions with the same key: the unique investigation idempotency index is authoritative. The losing transaction reloads the persisted row and applies the same replay/hash comparison.
- The API response is a creation-time snapshot; it is not rewritten after background identity resolution. To persist that exact response atomically, FastAPI generates the investigation and initial run UUIDs before insertion and includes them in the INSERT statements. Migration 005 grants `oauth_api` INSERT privilege on only the `id` column of these two tables. The grants and API 1 smoke test passed in disposable PostgreSQL 17 CI Run #45.

A later investigation read/status response or existing event history exposes the resolved application identity. API 2/3 response contracts must include the current `application_id` when available; those response shapes remain a separate A.4.1 blocker and must not be silently inferred here.

## Application-resolution stage

The existing `application_resolution` stage is responsible for establishing the canonical identity and linking it to the investigation.

1. Preserve the submitted input and derive candidate identity evidence from it.
2. Search existing canonical application records using verified identity evidence. A normalized display name is a lookup aid, not sufficient proof of identity; `normalized_name` is deliberately non-unique.
3. Reuse an existing application only when the evidence identifies the same canonical application.
4. If identity is established and no matching record exists, create one canonical application row.
5. Link the investigation to the selected application UUID.
6. Persist the successful stage output and corresponding existing stage-completion event in the same PostgreSQL transaction as canonical creation/reuse and the investigation link.
7. If any operation fails, roll back the entire transaction. Do not mark the stage complete while leaving a missing or partial link.
8. If multiple plausible applications remain, or evidence is insufficient, do not guess or create a speculative canonical record. Use the existing `application_identity` human-review path and leave `application_id` null until resolved.

The existing publication function rejects a guide publication when `application_id` is null. This is the final safeguard against publishing a guide with unresolved identity.

## Canonical identity and duplicate protection

The existing `oauth_applications.identity_key` unique constraint is the database-level duplicate-insert guard. The worker must generate a deterministic key from identity evidence that has been verified as belonging to the application. It must not derive a trusted identity solely from a fuzzy name match.

The approved key namespace and evidence precedence are now specified in `docs/application_resolution_stage_contract.md`. The canonical identity key is `domain:v1:<canonical_domain>` and must be based on verified official-domain evidence. Composio toolkit slugs and names remain supporting evidence only. The stage input/output JSON contracts, evidence record shape, deterministic resolution outcomes, human-review payload and transactional write boundary are defined in that document. No schema object or public contract surface is added.

On a unique-key conflict, the worker must reload the existing row and verify that its identity evidence is consistent before reuse. It must not blindly treat every uniqueness conflict as a successful match. If consistency cannot be established, route to human review.

Concurrent resolution of the same canonical identity is serialized by the unique `identity_key` constraint. The worker handles the conflict in a fresh statement/transaction snapshot and follows the verification rule above.

Canonical name, normalized name, URLs, aliases, toolkit slug, and metadata must not be silently overwritten when existing canonical values conflict. Reconciliation requires evidence and an explicit deterministic merge/update rule; otherwise request human review.

## Permission boundary

Migration 003 already implements the required boundary:

- `oauth_api`: may read applications; may insert investigations and initial runs; may not insert/update canonical applications; may not set `investigations.application_id`.
- `oauth_worker`: may read and create/update canonical applications; may update `investigations.application_id` under the worker-fenced policy.

No additional grant or RLS policy is required for this contract.

## Existing database fields and constraints

- `oauth_applications.id`: UUID primary key.
- `oauth_applications.identity_key`: unique, non-empty text.
- `oauth_applications.normalized_name`: indexed, intentionally not unique.
- `oauth_investigations.application_id`: nullable FK to `oauth_applications.id`, ON DELETE RESTRICT.
- `oauth_investigations.create_idempotency_key`: unique when non-null.
- `oauth_investigations.create_request_hash` and `create_response_json`: persist request identity and exact response replay.

No table or column schema change is required. Migration 005 supplies the narrow privilege change: add `id` to the existing `oauth_api` INSERT column grants on `oauth_investigations` and `oauth_investigation_runs`. FastAPI generates UUIDs and persists the complete response snapshot in the same transaction. This candidate grant migration has passed disposable PostgreSQL 17 CI; it has not been applied to shared Supabase.

## Required validation

The PostgreSQL 17 disposable CI test must verify:

1. API role can create an investigation with `application_id` null and create its initial queued run.
2. API role cannot insert a canonical application.
3. API role cannot update `investigations.application_id`.
4. Worker can create a canonical application and link it to an investigation associated with a run.
5. The unique identity key rejects a duplicate insert.
6. Existing publication safeguard rejects unresolved identity.
7. No test connects to shared Supabase; all data is synthetic and the CI database is disposable.

## Scope and deployment boundary

- Migration 003 remains unchanged.
- Migration 004 remains the separate API 10 candidate.
- No FastAPI/worker application code or shared Supabase schema is changed by this contract.
- The test is executed only in the PostgreSQL 17 CI service container.
