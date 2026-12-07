# API 1.4 — API 1 Route Integration

Status: **Implementation added; PostgreSQL 17 CI validation passed (Run #114).**

## Route

- `POST /api/v1/investigations`
- Success: HTTP 201 Created.
- Required header: `Idempotency-Key`. No format or maximum length is imposed by this increment.
- Request body uses the existing strict API 1.1 model and 8 KiB body guard.
- Successful response contains exactly the seven frozen fields:
  `investigation_id`, `application_id`, `run_id`, `trace_id`,
  `investigation_status`, `run_number`, and `created_at`.

## Request processing order

1. Enforce the 8 KiB request-body limit.
2. Validate the strict request body and classify the input.
3. Reject a missing or whitespace-only `Idempotency-Key`.
4. For explicitly supplied HTTPS URLs only, run bounded API-side DNS/address preflight.
5. For ordinary names, skip DNS preflight; scheme-less dotted text is not fetched as a URL.
6. Only after all request-time validation/preflight succeeds, begin the PostgreSQL create transaction.
7. Atomically insert the investigation, initial queued run, immutable response snapshot, and `investigation.created` event.
8. Return the exact creation-time response snapshot.

## Persistence and idempotency

- The API generates investigation, run, trace, and creation-event UUIDs before insertion.
- Original `application_input` is stored unchanged in `submitted_input`.
- Normalized explicit HTTPS URL is stored in `submitted_url`; names store SQL NULL.
- Optional scenario context is stored as `scenario_input` JSONB using the existing `scenario_description` key; omitted context stores an empty object.
- The investigation's `create_idempotency_key`, canonical request SHA-256, and exact seven-field response JSON are persisted in the same transaction as the initial run and creation event.
- Same key + same canonical request hash returns the stored response snapshot, even if the worker has since resolved `application_id`.
- Same key + different hash returns HTTP 409 `idempotency_conflict`.
- Concurrent duplicate keys are serialized by the existing unique partial index. The losing request reloads the persisted hash/snapshot and applies the same replay/conflict rule.
- Any failure in the three writes rolls back the whole transaction.

## Canonical identity and security boundaries

- API 1 never inserts a row into `oauth_applications`.
- API 1 never sets `oauth_investigations.application_id`; response value is JSON null at creation.
- The authenticated PostgreSQL `session_user` is checked as exactly `oauth_api` before any API 1 write, independently of the health probe. A privileged login using `SET ROLE oauth_api` is rejected.
- API 1 write connections enforce the approved 2-second lock timeout, 5-second statement timeout and 10-second transaction timeout.
- The existing `oauth_api` role and Migration 005's narrow generated-ID grants are used; no new grant or migration is introduced.
- DNS preflight is an acceptance-time check only. It does not authorize a later worker connection.
- Worker-side DNS revalidation, connection pinning, redirect validation, browser egress interception and network-level egress restrictions remain separate outstanding implementation work.
- No remote page is fetched and no Composio/provider integration is called by API 1.
- No new table, column, function, endpoint, event type, stage, event-envelope field, or guide property is added.

## Error mapping

- Invalid body, missing/blank idempotency header, invalid URL syntax/scheme, or DNS/address-policy rejection: HTTP 422 `validation_error`.
- Same key with a different canonical request hash: HTTP 409 `idempotency_conflict`.
- Missing API database configuration, a known database connection failure, or an authenticated database login other than `oauth_api`: HTTP 503 `service_unavailable`.
- Unexpected programming/data-integrity failure: HTTP 500 `internal_error`.
- Public error responses retain the shared five-field error object with `details: null`. No DNS answer, resolver reason, SQL text, constraint name, or internal address is exposed.

## Validation scope

Tests use synthetic request bodies and mocked DNS. Repository behavior is tested both with fake connections and against the disposable PostgreSQL 17 CI service using the `oauth_api` role. The API 1 repository verifies `session_user` inside every write transaction and configures the approved database timeout budgets. GitHub Actions Run #114 passed all 66 Python tests, including the real PostgreSQL API 1 create/event/idempotency integration test; the migration, security, SQL smoke, concurrency, rollback, and baseline-restoration steps also passed. No shared Supabase connection, live DNS request, outbound HTTP fetch, provider call, Railway change, secret change, deployment, or merge is performed by this increment.
