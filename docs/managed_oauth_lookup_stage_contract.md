# Composio Managed OAuth Lookup Stage Contract

Status: **Phase 2.3 implementation candidate**. This document specifies the implementation of the existing `managed_oauth_lookup` stage. It does not change the governing roadmap, database schema, public API, event catalogue, event envelope or published guide contract.

## 1. Responsibility

The stage begins only after Application Resolution has linked an application with verified `domain.v1` identity evidence. Before any Composio request, it revalidates the persisted evidence records using the same deterministic domain-resolution policy and checks that the resolved domain and identity key match the canonical application row.

It:

1. Reads the canonical application name and verified canonical domain.
2. Searches Composio's authenticated v3.1 toolkit directory.
3. Treats search results as candidates only; toolkit names and slugs are not identity proof.
4. Selects a candidate only when both its normalized display name and its `meta.app_url` hostname exactly match the resolved application, with no conflicting candidate or truncated result set.
5. Retrieves the selected toolkit by slug and rechecks the slug, normalized display name and official application URL.
6. Reads `composio_managed_auth_schemes` to determine whether `oauth2` is managed by Composio.
7. Captures a redacted allowlist of managed-app configuration identifiers, modes, default flags and available scopes.
8. Persists a versioned stage result, official source records and existing lifecycle events.

It does not create auth configs, initiate OAuth, connect provider accounts, create provider applications, infer OAuth requirements from toolkit descriptions, or execute provider-side setup.

## 2. Composio API

The implementation uses the documented v3.1 API:

- Search: `GET https://backend.composio.dev/api/v3.1/toolkits?search={canonical_name}&limit=100`
- Detail: `GET https://backend.composio.dev/api/v3.1/toolkits/{slug}`

Both requests use the project API key in the `x-api-key` header. The key is read from optional worker-only `COMPOSIO_API_KEY` configuration. It is never included in URLs, stage JSON, source records, event payloads, logs or exception messages.

The requests are restricted to the fixed `backend.composio.dev` HTTPS host, use the existing pinned-public-DNS resolver, disable proxy/environment configuration and automatic redirects, enforce a 12-second request timeout and cap response bodies at 1 MiB. Redirects are rejected rather than followed.

The toolkit search endpoint returns a project-accessible catalogue, not a promise that every possible application has a Composio integration. Therefore an unsupported result is scoped to the Composio catalogue visible to the configured project and the successful lookup performed.

## 3. Deterministic matching and outcomes

A toolkit candidate is accepted for detail lookup only when both deterministic signals match:

- Exact normalized toolkit display name.
- Exact HTTPS `meta.app_url` hostname equal to the already verified canonical domain.

Both must match the same single candidate. Name normalization uses Unicode NFKC compatibility normalization and case-folding while preserving letters and numbers across scripts; values containing no letters or numbers cannot establish a name match. A domain-only match is insufficient because distinct products can share a corporate domain. A name-only match, multiple exact matches, conflicting same-name/domain candidates, a truncated result set, malformed candidate entries or missing/unusable identity metadata produces `ambiguous`. Similar names or a shared corporate domain alone never produce `supported`.

The terminal lookup statuses are:

- `supported`: one identity-matched toolkit's detail record confirms `oauth2` in `composio_managed_auth_schemes`.
- `unsupported`: the successful search has no identity-matched toolkit, or the uniquely matched toolkit's detail record has no managed `oauth2` scheme.
- `ambiguous`: candidate identity cannot be established uniquely.
- `unavailable`: the API key is missing/invalid, the API is rate-limited or unavailable, a response is malformed, the request fails, or the detail record contradicts the search result.

An API or parsing failure is never converted into `unsupported`.

For a matched toolkit with no managed OAuth2 scheme, `provider_side_oauth_setup_required` is true. For a search with no matching toolkit, ambiguous identity or unavailable lookup, it is null because the stage cannot establish the provider-side setup path.

## 4. Managed configuration redaction

The stage retains only these fields from each `composio_managed_auth` entry:

- `managed_app_id`
- `is_default`
- `mode`
- `scopes.available`
- `user_scopes.available`

It does not persist client IDs, client secrets, authorization/token endpoints, arbitrary `auth_config_details`, credentials or unknown response properties. The raw Composio response is not stored in the database.

## 5. Persistence

No schema change is required.

- `oauth_investigation_stage_runs.input_json` stores `managed_oauth_lookup.input.v1`, the canonical identity and bounded request policy.
- `oauth_investigation_stage_runs.output_json` stores `managed_oauth_lookup.output.v1`, lookup status, identity match method, toolkit summary, managed-auth summary, limitations and source references.
- `oauth_guide_sources` stores the Composio search/detail endpoint URLs, HTTP outcome, response SHA-256 and redacted JSON excerpt. The official managed-auth directory URL is retained as the canonical documentation reference.
- Existing `stage.started`, `stage.completed`, `source.discovered` and `source.retrieved` events are used.

Network requests occur outside database transactions. All writes occur in a short lease-fenced transaction. No new table, column, function, API operation, event type, event-envelope field, dependency or service is introduced.

A missing API key is represented as `unavailable` in a completed stage result, not as unsupported and not as a worker startup failure.

## 6. Validation and operational boundaries

Unit tests use deterministic mocked Composio responses. PostgreSQL integration tests use disposable CI PostgreSQL and fake network responses. No live Composio requests or real OAuth actions are performed by CI.

The component is separately callable and is not wired into a complete run handler. The production worker remains fail-closed and is not activated by this phase.
