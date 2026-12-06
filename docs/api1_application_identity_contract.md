# API 1 — Application identity resolution contract

Status: Phase A.4.1 Blocker 2 approved contract. Migration 005 adds the narrow generated-ID INSERT grants required by this contract. The migration and API 1 smoke test passed in disposable PostgreSQL 17 CI (Run #45); no shared Supabase database was changed.

## Decision

API 1 creates an investigation and its initial queued run before canonical application identity is known. Its successful response MUST return `application_id: null` until the existing `application_resolution` stage has established and linked a canonical application.

API 1 MUST NOT create a provisional row in `private.oauth_applications`. The API role has no application INSERT privilege and no investigation `application_id` UPDATE privilege. The worker owns canonical application creation/reuse and the investigation link.

No table, callable `oauth_*` function, endpoint, event type, or investigation stage is added.

## API 1 request and response

The existing request fields remain unchanged:

- `application_input`: required submitted application name or URL.
- `scenario_description`: optional scenario context.
- `Idempotency-Key`: required request idempotency key.

The response retains the frozen fields: `investigation_id`, `application_id`, `run_id`, `trace_id`, `investigation_status`, `run_number`, and `created_at`.

For a newly created investigation, `application_id` is explicitly JSON null. It is not omitted, represented by an empty string, or populated with a guessed/provisional UUID.

The investigation stores the original submitted value in `submitted_input`; a parsed URL, when present, is stored in `submitted_url`. The original value is preserved for traceability. Scenario context is stored in `scenario_input`.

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

The exact key namespace and evidence precedence (for example, verified Composio toolkit identity versus verified official domain) are an implementation-level contract item to be finalized in A.4.2 alongside the application-resolution stage input/output schema. Until then, no particular key format is declared frozen by this document.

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
