# Phase A.5.3 — Synthetic Fixture Catalogue and API Contract Test Matrix

Status: **Proposed fixture and test specification.** This deliverable consolidates the former A.5.3 (Synthetic Test Fixtures) and A.5.4 (API Test Matrix). It translates the approved A.4.2 contracts and the A.5.1–A.5.2 environment rules into a reusable fixture catalogue and endpoint-by-endpoint test inventory. It does not claim these fixtures or FastAPI routes have been implemented.

## 1. Purpose and scope

This phase defines:
- The synthetic entities and lifecycle states required to exercise the frozen API contracts.
- Reusable fixture families and safe setup/teardown rules.
- A test matrix for all 11 existing public API operations.
- Shared assertions for exact response shapes, error envelopes, idempotency, pagination, redaction and read-only behaviour.
- Traceability from each test case to its owning contract and test layer.

This is a specification, not a fixture implementation. The fixture builders and executable HTTP tests will be implemented only when the application repository and FastAPI routes exist.

### 1.1 Frozen architecture constraints

All fixtures and tests must preserve:
- 9 existing database tables.
- 5 callable database functions.
- 11 public API operations.
- 9 investigation stages.
- 38 event types.
- 14 persisted event-envelope fields.
- 18 published-guide root properties.

No new database object, public endpoint, event type, stage, event-envelope field or persisted contract field is introduced by this phase. No shared Supabase write, migration, merge or deployment is authorized.

### 1.2 Source contracts

The following checked-in documents remain authoritative; this matrix does not supersede them:
- `docs/phase_a4_2_implementation_contract_freeze.md`
- `docs/api1_application_identity_contract.md`
- `docs/api2_3_investigation_read_contract.md`
- `docs/api5_run_event_history_redaction_contract.md`
- `docs/api6_8_guide_read_contract.md`
- `docs/api9_review_input_validation_contract.md`
- `docs/api10_explicit_resume_contract.md`
- `docs/api10_resume_compatibility_and_artifact_reuse.md`
- `docs/api11_health_version_exposure_contract.md`
- `docs/error_registry_http_status_matrix.md`
- `docs/event_payload_contract_matrix.md`
- `docs/phase_a5_1_2_testing_architecture_and_environment.md`

When a test case appears to conflict with an approved source contract, the source contract wins. Do not silently invent a response field, enum, error code, payload property, length limit or database column.

## 2. Fixture design and lifecycle rules

### 2.1 Fixture identity and repeatability

Use symbolic fixture aliases in test specifications (for example `APP-VERIFIED-A`, `INV-REVIEW-PENDING`). The fixture builder generates concrete UUIDs at setup time and returns an alias-to-UUID map to the test.

Recommended ID strategy:
- Derive deterministic UUIDs from a test-run namespace plus fixture alias (UUIDv5 or an equivalent deterministic method).
- Ensure the namespace is unique per CI job/test worker so parallel runs cannot collide.
- Never hard-code one globally shared UUID namespace across persistent environments.
- Use a fixed injected clock for deterministic timestamps where ordering or freshness is under test.

Each fixture builder must declare:
1. Required parent fixtures.
2. Rows/events/artifacts created.
3. Database role used for setup.
4. Expected state after setup.
5. Resources and files created outside PostgreSQL, if any.
6. Cleanup operation and whether cleanup is safe to retry.
7. Whether the fixture is safe for parallel use.

Fixture setup may use privileged setup access only in disposable test databases. The request under test must execute through the intended `oauth_api` or `oauth_worker` role. Do not make assertions through an owner connection and then claim the API role can see the same fields.

### 2.2 Test isolation

- Prefer one fresh fixture namespace per test or per test class when state is immutable.
- Mutable review, run, idempotency and lease fixtures must not be shared across parallel tests.
- Read-only tests may share immutable guide/application fixtures only when their setup is isolated and no test mutates them.
- Concurrency tests require separate database sessions and their own run/investigation fixtures.
- Every test must verify its expected state before executing the operation; a fixture with an unexpected starting state is a setup failure, not a product failure.
- Cleanup must not delete or mutate records outside the current test namespace.
- Tests that create browser artifacts must use a temporary directory/context and verify cleanup.
- A cleanup failure fails the test job; do not silently ignore it.

### 2.3 Synthetic-only data

Use reserved test domains such as `acme-oauth.example.test` and `northstar.example.test`. All network requests must be intercepted by controlled test adapters or local fixture hosts. The tests must not perform real documentation discovery, managed OAuth lookups, live OAuth authorization or third-party writes.

Use clearly synthetic source excerpts, claims, test plans, review prompts, screenshots and artifact bytes. Never copy production customer data or real credentials into fixtures.

## 3. Canonical fixture catalogue

The following catalogue defines the minimum reusable fixture families. It is intentionally expressed in terms of existing domain concepts and lifecycle states, not new database fields.

### 3.1 Canonical application fixtures

| Alias | Purpose | Required state/evidence | Used by |
|---|---|---|---|
| `APP-VERIFIED-A` | Normal resolved application | One canonical application with verified identity evidence, stable identity key, synthetic domain and website/developer URLs | API 1 resolution, APIs 2–3, worker, guide |
| `APP-VERIFIED-B` | Distinct second application | Different verified identity key and synthetic domain | Search isolation, list filtering, cross-investigation checks |
| `APP-AMBIGUOUS-A` | Ambiguous application candidate set | Two plausible synthetic candidates without sufficient evidence to choose | API 1 application-resolution review path |
| `APP-NOT-RESOLVED` | Investigation before resolution | No canonical application row linked; API read projections must return application fields as null | APIs 2–4 |
| `APP-DUPLICATE-IDENTITY` | Identity uniqueness conflict | Existing verified identity key with conflicting attempted duplicate insert | Worker identity and database integration tests |

Fixture notes:
- Names and URLs are synthetic; use `.example.test` domains and never fetch them externally.
- A normalized display name alone is not proof of canonical identity.
- Do not create provisional canonical application rows for API 1.
- Application aliases/metadata should be minimal and only populated when a test explicitly covers them.

### 3.2 Investigation and run lifecycle fixtures

| Alias | Purpose | Investigation/run state | Required linked data |
|---|---|---|---|
| `INV-QUEUED-INITIAL` | Newly created investigation | One investigation, latest run number 1, mode `initial`, status `queued` | No resolved application required; creation response snapshot |
| `INV-RUNNING-ACTIVE` | Active worker execution | Latest run `running` with current unexpired lease | One or more stage attempts, one started attempt with null status |
| `INV-FAILED-RESUMABLE` | API 10 eligible resume | Latest run `failed`, `last_error.retryable=true`, no unresolved review, valid compatible input/output/artifact snapshots | At least one completed compatible stage and one failed/incomplete stage |
| `INV-FAILED-NONRETRYABLE` | Resume rejection | Latest run `failed` with retryable false or missing classification | No pending review |
| `INV-FAILED-ARTIFACT-INVALID` | Resume integrity rejection | Latest run failed and otherwise eligible, but at least one required artifact is missing, inaccessible, duplicate or hash-mismatched | Corrupt/missing artifact resolver fixture |
| `INV-NEEDS-REVIEW` | Human review pending | Latest run `needs_review` | At least one pending investigation-level or stage-level review |
| `INV-REVIEW-RESOLVED` | Review response completed | Review completed/dismissed; review continuation marker is present under existing storage contract | Existing event history and immutable response snapshot |
| `INV-PARTIAL` | Partial run | Latest run `partial` | Prior stage history; API 10 must use retry, not same-run resume |
| `INV-COMPLETED` | Successful terminal run | Latest run `completed` | All required stage attempts terminal; one or more published guide versions |
| `INV-CANCELLED` | Cancelled terminal run | Latest run `cancelled` | Existing cancellation event/state |
| `INV-NO-RUN-LEGACY` | Defensive legacy read case | Investigation exists without a run | API 2–4 null/empty projections |
| `INV-SECOND-CANDIDATE` | Cross-record separation | Separate investigation associated with `APP-VERIFIED-B` | Independent run/event/guide records |

Important API 10 eligibility expectations:
- Only a latest `failed` run with `last_error.retryable=true`, no unresolved review and valid compatible inputs/artifacts is eligible for same-run resume.
- `running` with a valid lease is rejected; expired lease recovery belongs to the worker claim path.
- `needs_review` with a pending review is handled through API 9, not API 10 resume.
- `partial` requires retry.
- `completed` and `cancelled` are rejected.
- Retry creates a new run and performs no cross-run stage/artifact reuse in this version.

### 3.3 Review fixtures

| Alias | Stored input definition | Expected coverage |
|---|---|---|
| `REVIEW-REQUIRED-SINGLE` | One required `single_select` input with two allowed string options | Valid completion; missing key; unknown value |
| `REVIEW-OPTIONAL-SINGLE` | One optional `single_select` input with two allowed values | Omitted input; derived `provided_information` and empty decision |
| `REVIEW-MULTI-SINGLE` | Two independent `single_select` definitions | Complete submitted-input map and derived decision object |
| `REVIEW-EMPTY-INPUTS` | Empty stored inputs array | Completion rejected; dismissal allowed |
| `REVIEW-UNSUPPORTED-TYPE` | Stored input type other than `single_select` | Completion rejected with HTTP 422; no coercion |
| `REVIEW-ALREADY-RESOLVED` | Existing completed or dismissed review | Different idempotency key returns 409; same-key exact replay remains possible |
| `REVIEW-PENDING-SECOND` | Second independent pending review | First-valid-response and lock-order/concurrency tests |

Review fixture rules:
- Input definitions and option values are server-owned.
- Do not allow a client fixture to replace stored labels, option values, required flags or input types.
- Public completion input contains only `submitted_inputs` and `resolution_summary` inside `response`.
- `resolution` and `decision` are server-derived.
- Dismissal request has `response: null`; no client dismissal reason is accepted.

### 3.4 Event fixtures

Build event fixtures from the checked-in `docs/event_payload_contract_matrix.md` and the separate API 5 public redaction contract.

Required fixture groups:
- A valid representative for each of the 38 event types once its actual producer payload schema is available.
- A complete envelope-only baseline for the 20 event types whose migration has no event-specific required keys, using only source-grounded required properties.
- Valid and invalid examples for the 18 event types with non-empty required-key arrays.
- Causal parent/child pairs for stage, component, review and retry event relationships.
- Same-key/same-content replay and same-key/different-content conflict.
- Public redaction fixtures containing synthetic marker strings in internal metadata, errors, source URLs/excerpts, review prompts/answers and artifact references.

Do not invent missing nested payload schemas. For 20 event types and other incomplete nested structures, use only the checks documented by Migration 003 until actual producer call sites and representative payloads exist. API 5 public projection tests are a separate allowlist and must not be used as persisted producer schema tests.

### 3.5 Guide and artifact fixtures

| Alias | Purpose | Required data |
|---|---|---|
| `GUIDE-V1-INITIAL` | First published version | Complete persisted `guide_json` with the frozen 18 root properties, schema version, content hash and publication metadata |
| `GUIDE-V2-REVISION` | Second immutable version | Same investigation, next version number, controlled changed section(s), correct content hash |
| `GUIDE-NO-VERSION` | Existing investigation without published guide | No guide-version row |
| `GUIDE-VALIDATION-MISSING` | Defensive legacy validation case | Published version whose source run has no qualifying successful guide-validation stage; validation fields must be null |
| `ARTIFACT-VALIDATED` | Reusable artifact | UUID, registered type/schema, SHA-256 of actual bytes, opaque durable storage reference, status `validated` |
| `ARTIFACT-MISSING` | Missing object | Descriptor exists but resolver cannot retrieve bytes |
| `ARTIFACT-HASH-MISMATCH` | Tampered object | Resolved bytes differ from descriptor hash |
| `ARTIFACT-UNKNOWN-TYPE` | Unsupported resolver | Artifact type has no registered resolver |
| `ARTIFACT-REJECTED` | Invalid artifact | Status is rejected or merely created, not validated |

The frozen 18 guide root properties are:
`schema_version`, `application`, `scenario`, `managed_auth`, `overview`, `readiness`, `estimates`, `prerequisites`, `oauth_configuration`, `setup_steps`, `approval`, `blockers`, `agent_vs_human`, `testing`, `sources`, `evidence_summary`, `limitations`, `metadata`.

Guide fixture requirements:
- Preserve the exact JSON value in storage and API 8 response; never reconstruct or normalize it in the test.
- Validation metadata must come from the successful `guide_validation` attempt associated with that version's `source_run_id`.
- For revisions, `change_summary` compares the immediately preceding version for the same investigation and excludes root metadata.
- Guide versions are immutable; a revision creates another version and never edits the prior JSON.

### 3.6 Stage-attempt fixtures

Use the frozen nine stage names and pipeline order. The fixture builder must support:
- No attempt for a stage.
- Latest attempt completed with valid compatibility marker.
- Latest attempt started with null status.
- Latest attempt failed, blocked, needs_review or skipped.
- Multiple attempts where the greatest attempt number is not the first.
- A newer incomplete attempt after an older completed attempt (the older attempt must not be selected as reusable).
- Stage rows and source/evidence/test records linked to different stage-run IDs to detect accidental cross-attempt mixing.

The fixture builder must not synthesize a persisted `running` stage status; a started non-terminal stage is represented by `started_at IS NOT NULL` and `status IS NULL`.

## 4. Fixture-to-test coverage map

| Fixture family | API tests | Database/worker tests | Security/recovery tests |
|---|---|---|---|
| Canonical apps | API 1, 2, 3 | Identity resolution and uniqueness | Ambiguous identity must not be guessed |
| Investigation/run states | API 2, 3, 4, 10 | Claim/lease/stage lifecycle | Cross-record isolation and stale lease |
| Reviews | API 3, 9 | Review function and event atomicity | First-valid-response race, replay/conflict |
| Events | API 5 | Append/idempotency/causal checks | Public redaction and secret-marker absence |
| Guides | API 2, 3, 6, 7, 8 | Publication immutability | Corrupt hash, wrong version/source-run association |
| Artifacts | API 10 preflight and worker | Resolver/integrity validation | Missing/duplicate/unknown/rejected/hash-mismatch |
| Health | API 11 | Process/readiness adapters | No configuration or topology disclosure |

## 5. Shared HTTP contract assertions

Every API test must use the actual FastAPI route, request model, repository and serializer once those components exist. Unit tests for helper functions do not replace HTTP-level assertions.

### 5.1 Exact response shape

For each successful response:
- Assert exact top-level key set.
- Assert nested objects' exact key sets where the contract specifies them.
- Assert value types, enum values, nullable values and empty-array/object behavior.
- Assert no unapproved keys appear.
- Assert timestamps are valid ISO-8601 values where specified.
- Assert UUIDs parse and match the fixture's returned identity map.
- Assert pagination metadata and ordering exactly match the contract.
- Assert no worker/lease data, idempotency hash, raw error JSON, secret or unfiltered event payload leaks into public responses.

### 5.2 Exact error shape

All public API errors use exactly:
`error.code`, `error.message`, `error.details`, `error.retryable`, `error.request_id` under the top-level `error` object.

Assert:
- Exact five-field error object; `details` is null in this contract version.
- Stable code and endpoint-specific HTTP status match `docs/error_registry_http_status_matrix.md`.
- `request_id` is a valid UUID and is present.
- Validation/not-found/forbidden/conflict are non-retryable.
- 429 `rate_limited` is retryable and has integer `Retry-After` from 1 to 3,600 seconds.
- 503 `service_unavailable` is used only where the endpoint matrix permits it.
- No SQLSTATE, SQL message, stack trace, constraint name, provider secret, lease capability, private IP, raw transport exception or browser trace is exposed.
- API 9 unexpected failures remain HTTP 500; do not add a 503 case.

### 5.3 Read-only endpoint assertions

For APIs 2–8:
- Snapshot relevant rows before request.
- Call the endpoint as `oauth_api`.
- Assert the response matches the frozen projection.
- Assert no row, event sequence, idempotency state, run state or guide version changed.
- Use database assertions through an independent test observer only after the API call; the request itself must not gain extra privileges.

## 6. API-by-API executable test matrix

Test IDs below are stable logical identifiers. Concrete pytest function names may follow them (for example `test_api01_same_key_same_hash_replays_snapshot`). They are not new API operations or persisted fields.

### API 1 — Create investigation

Route: `POST /api/v1/investigations`

Request contract: required `application_input`, optional `scenario_description`, required `Idempotency-Key`. API body maximum is 8 KiB; application input maximum 2,048 characters; scenario description maximum 4,000 characters. Explicit HTTPS URLs are subject to the approved URL/SSRF policy. Scheme-less input is treated as an application name.

Success: HTTP 201 with exactly `investigation_id`, `application_id`, `run_id`, `trace_id`, `investigation_status`, `run_number`, `created_at`. Initial `application_id` is null; run number is 1, execution mode is initial and run status is queued.

| Test ID | Scenario | Expected assertion |
|---|---|---|
| API01-01 | Valid application name | 201; exact seven-field response; null application ID; one investigation, one initial queued run and creation event |
| API01-02 | Valid explicit HTTPS URL | Accepted by request validation; outbound resolution remains behind controlled test adapter |
| API01-03 | Scheme-less input | Classified as application name; no URL fetch |
| API01-04 | Same key and same canonical request | Exact original response snapshot replayed |
| API01-05 | Same key, different request hash | 409 `idempotency_conflict`; no second investigation/run |
| API01-06 | Concurrent same-key/same-request submissions | One persisted investigation/run; all successful callers receive the same snapshot |
| API01-07 | Missing idempotency header | 422 `validation_error`; no persisted writes |
| API01-08 | Empty/whitespace or over-limit input | 422; no persisted writes |
| API01-09 | Scenario at 4,000 and 4,001 characters | Boundary accepted/rejected exactly |
| API01-10 | Input at 2,048 and 2,049 characters | Boundary accepted/rejected exactly |
| API01-11 | Body at/over 8 KiB | Body limit enforced before database writes |
| API01-12 | Explicit HTTP, prohibited scheme, userinfo, IP literal or non-443 port | 422; no fetch; safe generic error |
| API01-13 | DNS mixed public/prohibited answers or rebinding fixture | Rejected; connection is not made to prohibited address |
| API01-14 | Redirect downgrade/private/metadata target or more than five redirects | Per-hop policy enforced; unsafe destination never contacted |
| API01-15 | Timeout, cumulative budget, response size or content-type violation | Controlled source outcome/error; no secret/internal network detail |
| API01-16 | Injected failure between investigation/run/event writes | Transaction rollback leaves no partial investigation/run/event/idempotency state |
| API01-17 | Worker later resolves canonical identity | Original API 1 creation snapshot remains unchanged; later read endpoints show current application link |

Existing evidence: SQL smoke covers API-generated IDs, immutable creation snapshot and identity permission boundaries. HTTP and URL/SSRF runtime cases remain unimplemented.

### API 2 — List investigations

Route: `GET /api/v1/investigations`

Contract filters: optional exact `status`; optional trimmed case-insensitive literal substring `q`; optional `limit` 1–100; opaque `cursor` only when limit is supplied. Ordering is `created_at DESC, investigation_id DESC`. Without limit, return all matches and null pagination limit/cursor with has_more false.

| Test ID | Scenario | Expected assertion |
|---|---|---|
| API02-01 | No filters, no rows | 200 exact empty items and default pagination |
| API02-02 | Multiple applications and statuses | Items reflect latest-run status and current canonical application link |
| API02-03 | Each allowed status filter | Exact latest-run status filtering |
| API02-04 | Invalid status / unknown query key | 422 `validation_error` |
| API02-05 | Literal search for `%` and `_` | Characters treated literally, not SQL wildcards |
| API02-06 | Empty/whitespace q | Treated as omitted |
| API02-07 | Limit lower/upper bounds 1 and 100 | Accepted; 0 and 101 rejected |
| API02-08 | Cursor without limit | 422 |
| API02-09 | First page with additional row | Opaque cursor returned; has_more true |
| API02-10 | Follow next cursor | No duplicates or omissions; stable descending tuple order |
| API02-11 | Tampered/malformed cursor | 422; no data leakage |
| API02-12 | Unresolved application | application_id and application are explicitly null |
| API02-13 | Investigation without run | latest_run and investigation_status are null |
| API02-14 | Published guide exists | Only latest guide summary; no guide_json |
| API02-15 | Projection leakage scan | No scenario, stage, review, worker, lease, idempotency hash or raw event data |

Existing evidence: SQL smoke covers database read projection and restricted run-field access. Cursor and HTTP route behavior remain outstanding.

### API 3 — Investigation detail

Route: `GET /api/v1/investigations/{investigation_id}`

Success response has exactly 13 top-level keys: `investigation_id`, `application_id`, `submitted_input`, `submitted_url`, `scenario_input`, `created_at`, `updated_at`, `application`, `investigation_status`, `latest_run`, `stage_progress`, `pending_reviews`, `published_guide`.

| Test ID | Scenario | Expected assertion |
|---|---|---|
| API03-01 | Resolved investigation | Exact 13-key projection and six-field application object |
| API03-02 | Unresolved investigation | application_id and application explicitly null |
| API03-03 | Latest run selection | Greatest run_number selected, not latest timestamp alone |
| API03-04 | Multiple attempts per stage | Greatest attempt_number only; frozen stage order |
| API03-05 | Started non-terminal stage | Null status preserved; current-stage rules not inferred from review |
| API03-06 | No run legacy fixture | latest_run and investigation_status null; stage_progress empty |
| API03-07 | Pending investigation-level review | Public pending review mapping from approved narrow view |
| API03-08 | Pending stage-level review | Review included; internal review metadata excluded |
| API03-09 | Completed/dismissed review | Not included in pending_reviews; response/idempotency details omitted |
| API03-10 | Latest published guide | Exact three-field published_guide pointer |
| API03-11 | Unknown valid UUID | 404 `investigation_not_found` |
| API03-12 | Malformed UUID | 422 `validation_error` |
| API03-13 | Sensitive projection scan | No lease, worker identity, raw error JSON, full event history or guide_json |

Existing evidence: SQL smoke covers database projection. FastAPI route and serializer tests remain outstanding.

### API 4 — Latest run read

Route: `GET /api/v1/investigations/{investigation_id}/runs/latest`

Success response has exactly `investigation_id`, `latest_run`, `stage_progress`. Latest run has exactly `run_id`, `run_number`, `execution_mode`, `status`, `started_at`, `completed_at`, `last_event_sequence`, `current_stage`. Each stage progress item has exactly `stage_name`, `attempt_number`, `status`, `started_at`, `completed_at`.

| Test ID | Scenario | Expected assertion |
|---|---|---|
| API04-01 | Investigation with active run | Exact response projection and current stage |
| API04-02 | Investigation with multiple runs | Greatest run_number only |
| API04-03 | Existing investigation with no run | 200; latest_run null and stage_progress [] |
| API04-04 | Stage attempts across all nine stages | Latest attempt per stage in frozen order |
| API04-05 | Started stage with null status | Null preserved; no synthetic running status |
| API04-06 | No currently running stage | current_stage null |
| API04-07 | Missing investigation / malformed UUID | 404 / 422 respectively |
| API04-08 | Sensitive-field scan | No stage input/output, worker/lease fields, raw errors or event history |

Existing evidence: contract is approved in the A.4.2 freeze; no dedicated API 4 projection smoke or HTTP route test was identified in the audited suite.

### API 5 — Run event history

Route: `GET /api/v1/runs/{run_id}/events`

Query: `after_sequence` default 0, minimum 0; `limit` default 100, range 1–500; unknown query keys rejected. Return ascending persisted sequence strictly greater than after_sequence. Public event has exactly the approved 14-field envelope. Public metadata is `{}`; artifact_refs is `[]`; producer and payload/error are allowlisted projections.

| Test ID | Scenario | Expected assertion |
|---|---|---|
| API05-01 | Existing run with events | 200; ascending sequence and exact public event envelope |
| API05-02 | after_sequence boundary | Only sequence values strictly greater than cursor |
| API05-03 | Limit 1 and 500 | Boundaries accepted; 0 and 501 rejected |
| API05-04 | Unknown query key / malformed UUID | 422 |
| API05-05 | Valid unknown run UUID | 404 `run_not_found` |
| API05-06 | Each event type with defined public schema | Exact event-specific public payload allowlist |
| API05-07 | All 38 event types | Producer/public projection mapping coverage; incomplete persisted payload schemas remain explicitly deferred |
| API05-08 | Synthetic secret marker in internal metadata | Marker absent; metadata exactly empty object |
| API05-09 | Synthetic artifact identifiers/refs | Public artifact_refs exactly empty array |
| API05-10 | Synthetic private source URL/excerpt | No unapproved source URL, excerpt or query string leaked |
| API05-11 | Synthetic review prompt/answer | No private prompt/answer content beyond the explicit public allowlist |
| API05-12 | Synthetic raw error/transport detail | Safe public error projection only |
| API05-13 | Producer mapping | Only controlled public producer values and fixed public version |
| API05-14 | Pagination under new event append | Existing page remains ordered; next request retrieves later sequence without duplication |
| API05-15 | Logs and Broadcast | No raw event payload, secret or protected metadata in logs/refresh signal |
| API05-16 | Repository query audit | Explicit selected columns; no SELECT * and no top-level idempotency column |

Existing evidence: SQL runtime smoke exercises append/idempotency and event lifecycle primitives. Public FastAPI serializer/repository redaction tests remain outstanding. Do not treat SQL envelope acceptance as proof of API 5 redaction.

### API 6 — Latest published guide metadata

Route: `GET /api/v1/investigations/{investigation_id}/guide`

Success response has exactly: `investigation_id`, `guide_version_id`, `version_number`, `schema_version`, `guide_status`, `readiness_score`, `readiness_breakdown`, `content_hash`, `published_at`, `validated_at`, `validation_report`, `change_summary`.

| Test ID | Scenario | Expected assertion |
|---|---|---|
| API06-01 | One published version | Exact 12-key metadata response; guide_status derived as published |
| API06-02 | Multiple versions | Greatest version_number selected |
| API06-03 | No published version | 404 `guide_not_found` when investigation exists |
| API06-04 | Missing investigation | 404 `investigation_not_found` |
| API06-05 | Validation stage exists | Select successful completed guide_validation attempt using approved attempt ordering |
| API06-06 | No qualifying validation attempt | validated_at and validation_report both null |
| API06-07 | Initial version | Initial change_summary and sorted changed sections |
| API06-08 | Revision | Compare with immediately previous version; exclude root metadata |
| API06-09 | No substantive section change | Empty changed_sections is allowed |
| API06-10 | Metadata-only endpoint | guide_json is not returned |

Existing evidence: SQL smoke covers guide metadata projection. HTTP status/shape and change-summary logic tests remain outstanding.

### API 7 — Published guide version history

Route: `GET /api/v1/investigations/{investigation_id}/guide-versions`

Query: limit default 20, range 1–100; offset default 0, minimum 0; unknown parameters rejected. Newest versions first. Response has exactly `investigation_id`, `versions`, `pagination`; pagination has `limit`, `offset`, `total`, `has_more`. Version items are metadata summaries and never embed guide_json.

| Test ID | Scenario | Expected assertion |
|---|---|---|
| API07-01 | Multiple published versions | Newest first; exact summary fields |
| API07-02 | Default pagination | limit 20, offset 0 |
| API07-03 | Limit boundaries | 1 and 100 accepted; 0 and 101 rejected |
| API07-04 | Offset boundary | 0 accepted; negative rejected |
| API07-05 | More rows than page | total counts all versions; has_more true |
| API07-06 | Last page | has_more false |
| API07-07 | No published versions | 200; versions [] and total 0 |
| API07-08 | Missing investigation | 404 |
| API07-09 | Unknown query parameter | 422 |
| API07-10 | Summary-only assertion | No guide_json in any version item |

Existing evidence: SQL smoke covers version history projection. HTTP pagination and status tests remain outstanding.

### API 8 — Exact published guide version

Route: `GET /api/v1/guide-versions/{guide_version_id}`

Success response contains the version metadata, validation metadata, change_summary and exact persisted `guide_json`.

| Test ID | Scenario | Expected assertion |
|---|---|---|
| API08-01 | Existing version UUID | 200; exact response keys and exact persisted guide_json equality |
| API08-02 | JSON nulls, arrays, nested values | No reconstruction, normalization or mutation |
| API08-03 | Version source-run association | validation metadata resolved using that version's source_run_id |
| API08-04 | Revision summary | Compared against preceding version for same investigation |
| API08-05 | Metadata-only changes | Do not mark substantive guide sections changed |
| API08-06 | Unknown valid UUID | 404 `guide_version_not_found` |
| API08-07 | Malformed UUID | 422 `validation_error` |
| API08-08 | Immutability | Repeated GETs return same JSON and content hash |
| API08-09 | No cross-investigation lookup | Requested version resolves only to its own persisted investigation/version |

Existing evidence: SQL smoke covers exact JSON read projection. HTTP route tests and content hash consistency checks remain outstanding.

### API 9 — Review response

Route: `POST /api/v1/investigations/{investigation_id}/reviews/{review_id}/response`

Required `Idempotency-Key`. Exact top-level request keys: `action`, `response`. Complete response has exactly `submitted_inputs`, `resolution_summary`; dismiss requires JSON null. Only stored `single_select` definitions are supported. Success HTTP 200 has exactly eight top-level fields and six nested latest_run fields.

| Test ID | Scenario | Expected assertion |
|---|---|---|
| API09-01 | Valid required single-select completion | 200; exact eight-field snapshot; review completed |
| API09-02 | Valid optional input omitted | Derived provided_information and empty decision |
| API09-03 | Multiple single-select inputs | Derived decision is submitted_inputs object |
| API09-04 | Valid dismissal | Request response null; review dismissed; fixed server dismissal semantics |
| API09-05 | Missing required key | 422; no mutation/event/idempotency consumption |
| API09-06 | Unknown input key | 422; no mutation |
| API09-07 | Invalid option value | 422; no mutation |
| API09-08 | Unsupported stored input type | 422; no coercion |
| API09-09 | Empty stored inputs complete | 422; review remains pending |
| API09-10 | Empty stored inputs dismiss | Valid dismissal |
| API09-11 | Extra top-level/nested fields | 422 due to strict extra-forbid models |
| API09-12 | Client submits resolution or decision | 422; server-derived fields are not client-controlled |
| API09-13 | Complete/dismiss action-response mismatch | 422 |
| API09-14 | Same key/same hash | Exact original response snapshot replay |
| API09-15 | Same key/different hash | 409 `idempotency_conflict` |
| API09-16 | Different key after resolution | 409 `review_already_resolved` |
| API09-17 | Unknown review | 404 `review_not_found` |
| API09-18 | Concurrent valid responses | First valid response wins; second sees resolved state; run-then-stage lock order |
| API09-19 | Injected failure before transaction commit | Review state, event and idempotency snapshot all roll back |
| API09-20 | Unexpected internal failure | 500 `internal_error`; never 503 for API 9 |
| API09-21 | Wrong database caller role | 403 `forbidden` |
| API09-22 | Replay after run/event state changes | Exact stored eight-field snapshot, not reconstructed mutable state |

Existing evidence: PostgreSQL runtime smoke exercises DB validation, exact eight-field response, replay/conflict and dismissal; Python canonicalization tests cover key order, UUID normalization, Unicode, strict fields and summary validation. FastAPI HTTP model and repository tests remain outstanding.

### API 10 — Explicit resume/retry

Route: `POST /api/v1/investigations/{investigation_id}/runs`

Required `Idempotency-Key`. Exact request is either `{"execution_mode":"resume"}` or `{"execution_mode":"retry"}`; unknown fields and other modes rejected. Success is HTTP 202 with exactly six fields: `investigation_id`, `run_id`, `run_number`, `execution_mode`, `status`, `created_at`.

| Test ID | Scenario | Expected assertion |
|---|---|---|
| API10-01 | Eligible failed run resume | 202; same run UUID/number; mode resume; queued |
| API10-02 | Retry after partial or eligible prior run | 202; new run UUID and incremented number |
| API10-03 | Retry new run history | Prior run/stage/event/source/evidence/test/artifact history preserved; no cross-run reuse |
| API10-04 | Failed run retryable false | Resume rejected 409 `run_not_resumable` |
| API10-05 | Failed run missing retryable classification | Resume rejected |
| API10-06 | Failed run with unresolved review | Resume rejected |
| API10-07 | Running with valid lease | Resume rejected |
| API10-08 | Running with expired lease | Explicit resume not used; worker claim path owns recovery |
| API10-09 | Needs_review with pending review | Resume rejected; API 9 required |
| API10-10 | Needs_review after review response | Existing review continuation path used, not API 10 resume |
| API10-11 | Partial run | Retry required; no same-run resume |
| API10-12 | Completed/cancelled run | Resume rejected |
| API10-13 | Active run exists | Retry rejected 409 `active_run_exists` |
| API10-14 | Same key/same canonical body hash | Exact stored six-field response replay |
| API10-15 | Same key/different hash | 409 `idempotency_conflict` |
| API10-16 | Concurrent retry requests | At most one active run; serialized run-number allocation |
| API10-17 | Fingerprint unchanged | Compatible completed stage can be reused within same run |
| API10-18 | Meaningful input/config/build/dependency change | Fingerprint changes; only transitive dependents invalidated |
| API10-19 | Newer incomplete attempt after older completed attempt | No fallback to older attempt |
| API10-20 | Artifact missing/duplicate/unknown/rejected/expired/hash mismatch | Fail closed; artifact not reused |
| API10-21 | Freshness missing/expired | External discovery/lookup result re-fetched; no assumed indefinite TTL |
| API10-22 | Unsafe browser side effect | No automatic repeat unless read-only/idempotent or cleanup verified |
| API10-23 | Guide publication already committed before crash | Reconcile existing immutable version; do not publish duplicate |
| API10-24 | API preflight | Bounded; no URL fetching, browser launch or artifact body download |
| API10-25 | Worker authoritative revalidation | Worker rejects stale/incompatible snapshot even if preflight accepted |
| API10-26 | Stale lease during resume execution | Stale worker cannot write/validate/consume artifact |

Existing evidence: SQL smoke and concurrency tests cover database-level same-run resume/idempotency/eligibility races. The application-level fingerprint, artifact resolver, freshness, browser side-effect and publication reconciliation plan is documented but not implemented or runtime-tested.

### API 11 — Health/version

Route: `GET /api/v1/health`

| Test ID | Scenario | Expected assertion |
|---|---|---|
| API11-01 | API process alive and dependencies ready | 200 minimal safe response with installed package metadata version |
| API11-02 | API process alive but readiness dependency unavailable | 503 with shared safe error envelope |
| API11-03 | Missing required configuration | Readiness fails safely; no configuration value disclosed |
| API11-04 | Database connection failure/timeout | 503 safe response; no DB details or exception text |
| API11-05 | Response disclosure scan | No env vars, hostnames, topology, credentials, database/provider details |
| API11-06 | Worker unavailable but API healthy | Do not imply API health proves worker health; worker health tested separately |
| API11-07 | Version source | Version comes from installed package metadata, not a hard-coded stale string |

Existing evidence: health/version contract exists. No route implementation or dedicated health test was identified in the audited repository.

## 7. Cross-API and lifecycle integration scenarios

The following scenarios verify interactions that isolated endpoint tests can miss.

| Scenario ID | Journey | Required assertions |
|---|---|---|
| XAPI-01 | Create → unresolved detail → worker identity resolution → detail/list | API 1 snapshot remains immutable; APIs 2/3 show current canonical link after resolution |
| XAPI-02 | Create → claim → started stage → latest run/events | API 4 stage progress and API 5 event sequence agree with persisted state |
| XAPI-03 | Pending review → detail → complete response → detail/events | Pending review disappears; exact API 9 snapshot replays; event history remains ordered |
| XAPI-04 | Pending review → dismiss → detail | Review is dismissed and omitted from pending_reviews; no completion answer is invented |
| XAPI-05 | Successful pipeline → publish guide → APIs 6/7/8 | Latest metadata, version history and exact guide JSON agree |
| XAPI-06 | Publish v1 → publish v2 revision | v1 immutable; v2 summary compares only with v1 and excludes root metadata |
| XAPI-07 | Failed eligible run → API 10 resume → worker claim | Same run identity; lease generation rotates; compatible same-run attempts reused only after worker verification |
| XAPI-08 | Partial run → API 10 retry | New run identity; prior run preserved; no cross-run reuse |
| XAPI-09 | API 5 redaction marker fixture | Synthetic secrets never appear in public response, logs or Broadcast |
| XAPI-10 | Parallel investigations for distinct applications | No application/run/review/guide/event data crosses fixture identity boundaries |
| XAPI-11 | Read endpoints during worker activity | Read projections remain transactionally consistent and never expose partial internal writes |
| XAPI-12 | Publication commit followed by simulated process crash | Restart reconciles the committed immutable guide; no duplicate version/event |

## 8. Prioritization and execution order

### P0 — Contract-critical baseline

Run first when FastAPI code is available:
- Exact request/response models and shared error envelope.
- API 1 create/idempotency/atomicity.
- APIs 2–4 read projections and no sensitive fields.
- API 5 explicit public projection and redaction.
- APIs 6–8 guide projections and exact JSON persistence.
- API 9 strict review validation/idempotency/atomicity.
- API 10 eligibility, same-run resume vs new-run retry.
- API 11 health/readiness non-disclosure.

### P1 — Concurrency and adversarial

- Same-key races and first-valid-review-response races.
- Pagination cursor tampering and boundary abuse.
- API 1 SSRF and redirect/DNS policy.
- API 5 leakage scans across all event producers.
- API 10 fingerprint/artifact/freshness/browser safety and publication crash reconciliation.
- Stale lease and worker ownership checks.

### P2 — Extended integration and operations

- Complete synthetic end-to-end journeys.
- Browser and controlled provider failures.
- Load/capacity testing under the separate A.5.6 CI/release plan.
- Railway staging smoke and deployment verification after explicit approval.

## 9. Implementation-ready test metadata

Each future executable test should report:
- Stable test ID from this matrix.
- Contract/source document and section.
- Test layer (unit/API/database/API-DB/worker/concurrency/security/browser/E2E/operations).
- Environment ID (local, disposable PostgreSQL CI, mocked browser/provider, Railway staging).
- Fixture aliases and generated UUID mapping (no secrets).
- Git commit SHA and CI workflow run ID.
- Request ID/trace ID/run ID when applicable.
- Expected and actual status/shape/state.
- Cleanup result.
- Sanitized failure evidence.

Do not log raw request bodies, credentials, lease capabilities, full browser storage, unredacted event payloads, provider responses or private network details.

## 10. Exit criteria for A.5.3

- [ ] Fixture catalogue covers canonical applications, investigation/run states, reviews, events, guide versions, artifacts and stage attempts.
- [ ] Fixture identity, isolation, deterministic time, setup and cleanup rules are specified.
- [ ] All 11 public APIs have test IDs and positive, negative and boundary scenarios appropriate to their contracts.
- [ ] API 5 redaction tests are distinct from persisted event payload validation.
- [ ] API 9 strict input, first-valid-response, idempotency and HTTP 500 behavior are preserved.
- [ ] API 10 resume/retry, compatibility, artifact and side-effect rules are represented without weakening the approved contract.
- [ ] All 18 guide root properties and exact guide JSON behavior are covered.
- [ ] Cross-API journeys cover create, worker progression, reviews, guides, resume/retry and publication recovery.
- [ ] Existing DB test evidence is distinguished from missing HTTP/application implementation.
- [ ] No unknown event payload schema is invented.
- [ ] No frozen architecture count or approved API contract is changed.
- [ ] No shared Supabase modification, merge or deployment is performed.

## 11. Handoff to A.5.4

Next consolidated deliverable: **A.5.4 — Database, Worker and Recovery Validation Plan**, combining the former A.5.5, A.5.6 and A.5.7.

It will turn these fixture families into database security/integration scenarios, nine-stage worker lifecycle tests, lease fencing, concurrency, idempotency, retries, crash recovery and publication reconciliation. It must continue to use disposable PostgreSQL 17 and deterministic provider/browser adapters; shared Supabase remains out of scope unless separately authorized.

No fixture code, FastAPI implementation, database migration, shared Supabase change, merge or deployment is authorized by this document.
