# API 10 Compatibility and Artifact Reuse — Implementation Test Plan

Status: **Draft implementation test plan derived from the user-approved API 10 compatibility contract (2026-12-07).** This document defines validation work; it is not evidence that implementation or tests exist or pass.

Primary contract: `docs/api10_resume_compatibility_and_artifact_reuse.md`.

## 1. Scope and invariants

Validate same-run resume compatibility, deterministic fingerprints, stage dependency invalidation, immutable stage-attempt history, artifact integrity, freshness, browser side-effect safety and guide-publication idempotency.

Frozen constraints:
- Nine existing stages; no new stages.
- Nine existing tables; no new tables or columns.
- Five existing callable `private.oauth_*` functions; no new callable DB function.
- Eleven existing API operations; no new endpoint.
- 38 event types and the 14-field persisted event envelope remain unchanged.
- API 10 successful acceptance returns HTTP 202; this does not mean execution completed.
- Same-run resume preserves run ID and run number.
- Retry creates a new run and performs no cross-run reuse in this version.
- Preserve worker lease fencing, event idempotency and existing RLS/grants.
- No shared Supabase changes, merge or deployment until separately authorized.

## 2. Test environment and fixtures

Use disposable PostgreSQL 17 CI and isolated worker/runtime test fixtures. Never run destructive or side-effecting cases against real third-party accounts.

Prepare deterministic fixtures for:
1. One synthetic investigation with a resolved application and a failed, retryable latest run.
2. A complete nine-stage history with successful stage attempts, JSONB input/output snapshots and known dependency hashes.
3. Source, evidence-claim and test-run rows linked to explicit stage-run IDs.
4. Artifact fixtures for each registered artifact type, including durable resolver references and controlled content bytes.
5. A valid immutable published guide JSONB document with exactly 18 required root properties.
6. External-source freshness fixtures with fixed observation timestamps and explicit maximum ages.
7. Browser test fixtures categorized as read-only, idempotent/retry-safe, cleanup-required and non-repeatable.
8. A second investigation/candidate-like synthetic identity to test isolation boundaries.
9. Legacy stage attempts without compatibility metadata.
10. Expired and rotated worker lease fixtures.

All clocks, model/provider responses, external source content, browser versions and artifact bytes must be deterministic or explicitly stubbed.

## 3. Unit tests — canonicalization and fingerprinting

### 3.1 Canonical JSON shared vectors

- Same object with different key insertion order produces identical bytes/hash.
- Array reordering changes the hash.
- Explicit null differs from an omitted property.
- Unicode is encoded as UTF-8 with `ensure_ascii=False`.
- Compact separators and sorted keys match the project's established serializer.
- NaN and positive/negative Infinity are rejected.
- Unsupported/non-JSON values are rejected before hashing.
- Numeric values use the exact JSON representation expected by the canonical serializer; no implicit rounding or string coercion.

### 3.2 Stage fingerprint composition

For each stage, prove identical effective input, effective configuration, build ID, implementation version and dependency fingerprints produce the same stage fingerprint.

Change each field independently and prove the fingerprint changes:
- stage name/schema version;
- effective input;
- effective configuration;
- worker build ID;
- stage implementation version;
- each dependency stage fingerprint;
- each dependency output hash;
- exact model ID and provider;
- prompt/template version;
- output schema version;
- retrieval limits/source-selection policy;
- browser/runtime, test harness and network-egress policy;
- opaque secret reference/version.

Also prove:
- Attempt number, run ID, stage-run ID, trace ID, event sequence, idempotency key, lease capability, worker identity and non-semantic timestamps do not affect the fingerprint.
- Secret values, tokens, cookies and authorization headers never appear in persisted snapshots or logs.
- A credential rotation changes the fingerprint only through its opaque stable secret-reference/version.

### 3.3 Snapshot immutability

- New stage attempts persist all resolved defaults and effective configuration.
- Missing or unresolved defaults make the stage non-reusable.
- Existing worker permissions prevent mutation of completed stage input snapshots.
- No application path mutates prior completed output or compatibility markers.
- New attempts are used for recomputation.

## 4. Dependency graph and invalidation tests

Verify every edge in the approved nine-stage graph:

| Stage | Expected dependencies |
|---|---|
| application_resolution | None |
| documentation_discovery | application_resolution |
| managed_oauth_lookup | application_resolution |
| evidence_extraction | documentation_discovery, managed_oauth_lookup |
| test_planning | evidence_extraction |
| browser_execution | test_planning |
| guide_composition | documentation_discovery, managed_oauth_lookup, evidence_extraction, browser_execution |
| guide_validation | guide_composition |
| guide_publication | guide_validation |

Required scenarios:
- Change application resolution: all eight downstream stages become incompatible.
- Change documentation discovery: evidence extraction, test planning, browser execution, guide composition, guide validation and guide publication become incompatible; managed OAuth lookup remains independently reusable.
- Change managed OAuth lookup: corresponding downstream dependent stages become incompatible; documentation discovery remains independently reusable.
- Change evidence extraction: test planning, browser execution, guide composition, guide validation and publication invalidate.
- Change test planning: browser execution, guide composition, validation and publication invalidate.
- Change browser execution: guide composition, validation and publication invalidate.
- Change guide composition: validation and publication invalidate.
- Change guide validation: publication invalidates.
- Change only guide publication configuration: publication compatibility alone is evaluated; no upstream work is rerun unless its own dependencies/configuration changed.

Verify transitive invalidation and verify unrelated independent branches remain reusable.

## 5. Reuse decision and attempt-history tests

- Only the latest attempt by `attempt_number` is considered.
- Do not fall back to an older completed attempt if a newer attempt is failed, skipped, needs review, blocked, non-terminal or lacks output.
- Completed status alone is insufficient.
- Require non-null start/completion timestamps and an object output snapshot.
- Missing input/output markers, unsupported marker schema versions or malformed hashes fail closed.
- Recomputed stage fingerprint must equal the stored fingerprint.
- Output, component-execution, artifact-manifest and domain-projection hashes must all match.
- A compatible stage is reused without modifying its prior attempt.
- An incompatible stage receives a new attempt; prior attempts and domain records remain unchanged.
- Downstream stages consume only the selected attempt's output and records.
- New source/evidence/test records are linked to the new stage-run ID, never appended to or mixed with historical attempt projections.
- Partial or unknown stage state does not become a synthetic `running` state.

## 6. Domain projection and provenance tests

For each relevant stage:
- Select source/evidence/test records only by the chosen `stage_run_id`.
- Canonicalize record arrays in stable primary-key order.
- Include every business field affecting downstream behavior.
- Exclude maintenance timestamps unless the contract makes them semantically meaningful.
- Evaluate freshness timestamps separately.
- Detect row insertion, deletion or business-field modification after completion.
- Verify old-attempt records cannot leak into the new attempt's projection.
- Verify stage result references resolve to the expected domain records and source provenance.
- Verify application identity snapshot agrees with the investigation's canonical application link.

## 7. Artifact resolver and integrity tests

For every supported artifact type:
- Resolver registration exists and identifies a durable backing mechanism.
- Artifact descriptor contains artifact UUID, type, schema version, SHA-256 content hash, stable opaque storage reference and status `validated`.
- Resolver retrieves exact bytes and recomputes SHA-256.
- Canonical manifest sorting by artifact ID is deterministic.
- Same manifest produces same manifest hash regardless of descriptor insertion order.

Reject reuse for:
- Missing descriptor or missing referenced artifact.
- Duplicate artifact ID or ambiguous mapping.
- Unknown artifact type or schema version.
- No registered resolver.
- Temporary local path, expiring signed URL, browser-session path or secret-bearing storage reference.
- Artifact status created, rejected or any value other than validated.
- Expired, inaccessible or unresolved backing object.
- Content-hash mismatch.
- Manifest hash mismatch.
- Artifact referenced by result/domain record but absent from manifest.
- Descriptor present but not referenced by any permitted result/domain record, unless the artifact type's contract explicitly permits it.

Tamper with artifact bytes after completion and prove reuse is blocked. An empty manifest is accepted only if no result or linked domain row references an artifact.

## 8. Freshness tests

For documentation discovery and managed OAuth lookup:
- Within configured freshness age and unchanged content/revision: eligible for reuse.
- Exactly at the freshness boundary: test the explicitly implemented comparison operator and freeze expected behavior.
- Beyond configured freshness age: refetch and invalidate dependent stages.
- Missing TTL, missing observation time, missing source revision/content hash or unknown freshness-policy version: never assume indefinite freshness; refetch.
- Inaccessible/negative retrieval results also expire according to explicit bounded freshness.
- Changed ETag/revision/body hash invalidates the source result even inside the TTL.
- Clock skew or invalid timestamps fail closed.

Test configuration values are explicit and injected; do not invent a universal TTL.

## 9. Browser execution and side-effect tests

- Read-only test can be reused while all compatibility and freshness checks pass.
- Idempotent/retry-safe test can be rerun only when its declared contract supports it.
- Cleanup-required test cannot rerun until cleanup has been independently verified.
- Unknown or non-idempotent external side effect is never automatically repeated.
- If an incompatible browser result cannot safely be repeated, API preflight rejects before acceptance when detectable.
- If the unsafe condition is discovered only after HTTP 202, worker must not consume stale output or pretend the request was rejected synchronously. It follows the existing human-review or sanitized failure lifecycle.
- Verify target environment, fixture version, browser binary/runtime, Playwright version, test harness and egress policy are all compatibility inputs.
- Verify browser network egress remains subject to the approved API 1 SSRF policy.
- Verify no test executes against real production OAuth credentials/accounts.

## 10. Guide publication reconciliation tests

- No guide version exists for the source run: publish once.
- Exactly one valid guide version exists: validate investigation/run/application identity, exact 18-root-property structure, metadata and content hash; reconcile without calling publication again.
- Existing version is valid but publication stage attempt is incomplete: create a new publication-stage attempt referencing the existing guide version and complete without republishing.
- More than one version exists for the same source run: fail closed; do not insert another.
- Existing version has mismatched source run, investigation or application: fail closed.
- Stored guide JSON or content hash is corrupted: fail closed.
- Simulate crash after publication transaction commits but before worker observes success; resume must reconcile existing version without duplicate publication.
- Verify guide JSONB remains immutable and API 8 still returns exact stored JSON.

## 11. API preflight, idempotency and worker lease tests

### API 10 preflight

- API checks the approved failed/retryable/latest-run/no-pending-review eligibility rules.
- API performs bounded structural checks only; it does not fetch external sources, launch Playwright or download artifact bodies.
- Same idempotency key and same request hash returns the exact original response.
- Same key with different request hash returns 409 using the approved error code.
- Row locking and active-run uniqueness serialize concurrent requests.
- Accepted resume preserves run ID/run number and returns HTTP 202.
- Retry creates a new run and performs no cross-run reuse.

### Worker authoritative validation

- After claim, worker verifies the current lease and recomputes fingerprints, freshness, domain projections and artifact hashes before consuming prior outputs.
- Stale worker/lease generation cannot validate, consume, mutate or publish artifacts.
- Lease renewal failure stops further writes/consumption.
- Artifact corruption discovered after acceptance routes through existing safe failure/review lifecycle; no stale reuse.
- Worker cannot change immutable prior attempts.
- Resume preserves event sequence/idempotency semantics and emits only existing event types.

## 12. Legacy compatibility tests

- Legacy stage attempt without `__resume` metadata is incompatible and rerun.
- Legacy artifacts without complete descriptors/resolvers are not reused.
- Legacy source/evidence/test records remain untouched.
- Legacy browser test with unknown repeatability is not automatically rerun.
- If safe recomputation is impossible, resume is rejected during preflight when detectable or follows safe worker failure/review handling after acceptance.

## 13. Security, regression and architecture tests

- No new table, column, callable DB function, API endpoint, event type, stage or persisted event-envelope field.
- Existing grants/RLS and API/worker role boundaries remain unchanged.
- Browser/WeWeb never receives database credentials, service-role key, worker credentials, lease capability, provider secret or artifact resolver internals.
- Public API error responses/logs do not reveal raw artifact paths, private URLs, secret references, provider payloads, DNS answers, private addresses or transport exceptions.
- API 5 event redaction and API 11 minimal health response contracts remain unaffected.
- API 1 URL/SSRF protections remain active for all source and browser fetches.
- Existing API 10 smoke, concurrency, rollback, idempotency and worker claim/lease tests continue to pass.

## 14. CI execution order

1. Static schema/contract assertions and canonical JSON shared vectors.
2. Unit tests for fingerprints, dependency manifests and artifact descriptors.
3. Disposable PostgreSQL 17 migration/security/privilege tests.
4. Stage history, domain projection and invalidation integration tests.
5. Artifact resolver and content-integrity tests.
6. Freshness and browser side-effect tests using isolated fixtures.
7. Guide publication crash/reconciliation tests.
8. API 10 idempotency/concurrency/preflight tests.
9. Worker lease fencing and authoritative validation tests.
10. Full regression suite and architecture inventory assertions.

CI must fail closed on any mismatch. Do not enable artifact reuse or resume in a deployment until all mandatory test groups pass.

## 15. Evidence and completion criteria

For each test group record:
- Test ID and scenario.
- Exact code commit and test-run ID.
- Fixture/setup identifier (synthetic only).
- Expected result and actual result.
- Pass/fail.
- Relevant sanitized logs/assertions.
- Any defect and linked issue/PR.

The contract is implementation-validated only when all mandatory groups pass on the same candidate commit, including worker runtime and disposable PostgreSQL 17 tests. A documentation commit or SQL-only workflow is not sufficient.

No application code, database migration, shared Supabase modification, merge or deployment is authorized by this test-plan document.
