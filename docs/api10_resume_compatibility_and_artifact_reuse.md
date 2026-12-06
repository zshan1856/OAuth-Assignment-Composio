# API 10 — Deterministic Compatibility Fingerprint and Artifact Reuse

Status: **User-approved contract (2026-12-07).** The user explicitly approved this fingerprint, stage dependency, artifact-integrity, freshness, side-effect and publication-reconciliation algorithm. Implementation and runtime validation remain outstanding. The API 10 run-state eligibility mapping and HTTP 202 response are already approved. This document records the approved application-level fingerprint, stage dependency, artifact-integrity and reuse rules. It does not claim that these rules are implemented or tested.

This proposal preserves the frozen architecture: nine existing tables, five callable `private.oauth_*` functions, eleven API operations, nine stages, 38 event types and the existing 14-field event envelope. It adds no table, column, callable function, endpoint, event type, stage or persisted event-envelope field. Compatibility metadata is stored inside existing stage-run JSONB fields.

## 1. Design principles

1. Reuse only when compatibility can be demonstrated deterministically.
2. If compatibility is missing, ambiguous, stale or cannot be verified, do not reuse the result.
3. Recompute only the invalidated stage and its dependent stages; independent branches may remain reusable.
4. Never delete or overwrite prior stage attempts or their source/evidence/test records. They remain audit history.
5. Do not reuse a result merely because its stage status is `completed`.
6. Never expose or persist provider credentials, cookies, tokens or secret values in compatibility snapshots. If a credential affects output, record only a stable secret-reference/version identifier.
7. Same-run resume and new-run retry have different reuse boundaries. This proposal enables reuse within the same run only. Retry starts fresh; cross-run artifact reuse is disabled in this version.

## 2. Deterministic fingerprint format

### 2.1 Canonical JSON

Use the established Python canonical serializer already used by the project:

```python
json.dumps(
    value,
    sort_keys=True,
    separators=(",", ":"),
    ensure_ascii=False,
    allow_nan=False,
).encode("utf-8")
```

Fingerprint: lowercase hexadecimal SHA-256 of those UTF-8 bytes.

Rules:
- Object key order is irrelevant.
- Array order is significant unless the contract for that specific manifest explicitly sorts it.
- JSON null differs from an omitted property.
- NaN and Infinity are rejected.
- Resolve and materialize all defaults before taking the snapshot. An implicit or unknown default makes the stage non-reusable.
- Do not include attempt number, run ID, stage-run ID, event sequence, trace/request IDs, idempotency keys, lease values, worker identity, log data or non-semantic timestamps in the stage fingerprint.
- Meaningful timestamps, such as evidence observation time or freshness evaluation time, remain part of the relevant domain/freshness checks.

### 2.2 Immutable stage input snapshot

New stage attempts use the existing `input_json` column with this application-level structure:

```json
{
  "effective_input": {},
  "effective_config": {},
  "__resume": {
    "schema_version": "1",
    "stage_name": "documentation_discovery",
    "worker_build_id": "immutable-build-identifier",
    "stage_implementation_version": "documentation-discovery-v1",
    "effective_input_hash": "64-character-sha256",
    "effective_config_hash": "64-character-sha256",
    "dependency_fingerprints": [],
    "stage_fingerprint": "64-character-sha256"
  }
}
```

- `effective_input` contains the complete normalized input actually consumed by the stage.
- `effective_config` contains all resolved settings that can affect its result: model/provider and exact model ID, prompt/template version, output schema version, retrieval limits, source-selection rules, browser/runtime versions, policies, feature flags and other relevant parameters.
- `worker_build_id` is an immutable build/artifact identifier, not a mutable label. It is internal and never returned by API 11. This is deliberately conservative: any worker build change invalidates all stage fingerprints, even if a particular stage's logic did not change. A later optimization could use stage-specific build identities, but must not weaken the version checks.
- `stage_implementation_version` changes whenever the stage's semantic behavior changes.
- If credentials affect execution, include an opaque secret reference/version, never the secret itself.
- The worker inserts this snapshot when it creates the stage attempt. The existing worker grant does not allow updating `input_json`, which is desirable: the snapshot remains immutable.

### 2.3 Fingerprint calculation

Build this normalized envelope:

```json
{
  "schema_version": "1",
  "stage_name": "documentation_discovery",
  "worker_build_id": "immutable-build-identifier",
  "stage_implementation_version": "documentation-discovery-v1",
  "effective_input_hash": "sha256...",
  "effective_config_hash": "sha256...",
  "dependency_fingerprints": [
    {
      "stage_name": "application_resolution",
      "stage_fingerprint": "sha256...",
      "output_hash": "sha256..."
    }
  ]
}
```

Sort dependency entries in the declared dependency order. Compute the stage fingerprint as SHA-256 of the canonical JSON envelope.

The stage fingerprint therefore changes if the effective input, effective configuration, worker build, stage implementation or any dependency result changes. A model name alone is insufficient: exact model ID, prompt version, structured-output schema and relevant generation settings belong in the effective configuration.

### 2.4 Completion/integrity marker

The existing `output_json` uses this application-level wrapper:

```json
{
  "result": {},
  "__resume": {
    "schema_version": "1",
    "stage_fingerprint": "sha256...",
    "output_hash": "sha256...",
    "artifact_manifest_hash": "sha256...",
    "domain_projection_hash": "sha256..."
  }
}
```

The stage's business output is under `result`; downstream stages must consume `result`, not the reserved `__resume` object.

Before the terminal `stage.completed` event is committed, the worker writes the output and its integrity marker in the same transaction as the terminal event. The output hash covers:
- canonical `result`;
- the persisted `component_executions` projection;
- the sorted validated artifact manifest; and
- the stage-specific persisted domain-record projection.

The marker is not included in its own hash. The worker must never modify a completed stage's result or marker. A new attempt is created instead.

## 3. Stage dependency graph

The nine existing stages retain their names and order. Their semantic dependency graph is:

| Stage | Required dependencies |
|---|---|
| 1. `application_resolution` | None |
| 2. `documentation_discovery` | `application_resolution` |
| 3. `managed_oauth_lookup` | `application_resolution` |
| 4. `evidence_extraction` | `documentation_discovery`, `managed_oauth_lookup` |
| 5. `test_planning` | `evidence_extraction` |
| 6. `browser_execution` | `test_planning` |
| 7. `guide_composition` | `documentation_discovery`, `managed_oauth_lookup`, `evidence_extraction`, `browser_execution` |
| 8. `guide_validation` | `guide_composition` |
| 9. `guide_publication` | `guide_validation` |

Each stage fingerprint includes the fingerprint and output hash of each required dependency. If one dependency changes, only its transitive dependents become incompatible. An independent branch can still be reused; for example, a change to documentation discovery does not by itself invalidate a still-compatible managed OAuth lookup.

## 4. Stage-specific compatibility inputs

The following are minimum required semantic inputs, not a claim that these fields already exist in the current application code.

| Stage | Effective inputs/configuration that must be fingerprinted | Additional validation |
|---|---|---|
| Application resolution | Exact original `submitted_input`, normalized `submitted_url` when applicable, URL/identity policy version, resolver implementation version | The resolved application row must still exist and its canonical identity snapshot must agree with the investigation link and stage result |
| Documentation discovery | Resolved application identity snapshot; discovery queries, allowed-source rules, URL normalization and retrieval policy versions | Hash the stage's source-record projection, including canonical URL, authority, retrieval outcome and content hash. Retrieved and negative/inaccessible results require an explicit freshness policy |
| Managed OAuth lookup | Resolved Composio toolkit slug; managed-auth directory/source identity; lookup parameters and parser/schema version | Record a stable directory revision, ETag or response content hash. If none is available, use the response-body hash. Require explicit freshness policy |
| Evidence extraction | Source manifest and managed-auth dependency hashes; claim schema, extraction prompt/version, exact model and generation settings | Hash the evidence-claim rows linked to this exact stage attempt, including claim text/key, evidence level, confidence, verification and source references |
| Test planning | Evidence dependency hash; original scenario input; test-plan schema, planning prompt/version, model and settings | Hash the exact test plan output. Do not mix test plans from older attempts |
| Browser execution | Test-plan hash; Playwright/browser binary and runtime versions; test harness version; network-egress policy; target environment and test-fixture version | Hash test-run rows and artifacts linked to this exact browser stage attempt. Apply the side-effect and freshness rules in §7 |
| Guide composition | Documentation, managed-auth, evidence and browser-result dependency hashes; scenario; guide schema/prompt/model versions and settings | Hash the complete draft guide result and associated artifacts |
| Guide validation | Guide-composition output hash; validator implementation/ruleset version; guide schema version | Hash the validation report and validation result |
| Guide publication | Validation fingerprint and validated guide content hash | Reconcile against an existing immutable guide version before any publication call; see §8 |

For persisted source/evidence/test records, compute the domain projection from records linked to the selected `stage_run_id`, not all records for the run. Stable primary-key order is used when canonicalizing row arrays. Include all business fields that affect downstream behavior; omit database-maintenance fields such as `created_at`/`updated_at` unless the field is semantically meaningful. Freshness timestamps are evaluated separately.

## 5. Artifact manifest and integrity validation

### 5.1 Required descriptor for reuse

The existing `stage_runs.artifacts` JSONB array is populated by the existing `artifact.created`, `artifact.validated` and `artifact.rejected` event path. For an artifact to be reusable, its descriptor must include:

- `artifact_id`: stable UUID.
- `artifact_type`: registered artifact type.
- `schema_version`: explicit artifact schema version.
- `content_hash`: lowercase 64-character SHA-256 of the artifact's actual content.
- `storage_ref`: stable opaque reference that the existing artifact resolver can resolve.
- `artifact_status`: exactly `validated`.

A resolver registry maps each supported `artifact_type` to the existing durable backing mechanism and validation routine. The resolver must retrieve the artifact and recompute its SHA-256 before reuse. If the existing runtime has no durable resolver for an artifact type, that artifact is not reusable.

Do not use expiring signed URLs, temporary local paths, browser-session paths or secret-bearing URLs as `storage_ref`. No new storage service or database table is introduced by this proposal.

### 5.2 Manifest validation

Before reuse:

1. Every artifact reference in the stage result and linked domain records must resolve to exactly one descriptor.
2. Every descriptor must be `validated`, have a registered type/schema and a stable durable reference.
3. Resolve the actual content and compare its SHA-256 to `content_hash`.
4. Reject missing, duplicate, unknown, rejected, merely-created, expired or hash-mismatched artifacts.
5. Canonicalize descriptors sorted by `artifact_id` and compute `artifact_manifest_hash`.
6. Recompute the stage output and domain-projection hashes and compare them with the stored completion marker.

An empty manifest is valid only when the stage result and linked records reference no artifacts. An artifact that cannot be resolved is not silently ignored.

The existing SQL event validator currently validates the artifact UUID but does not enforce these content-integrity fields. This proposal therefore requires strict worker/application validation and tests; it does not claim the database currently enforces artifact integrity.

## 6. Reuse decision and invalidation algorithm

For each stage, select only the latest attempt by `attempt_number`. Do not fall back to an older completed attempt if a newer attempt exists.

A stage is reusable only when all conditions hold:

1. The latest attempt has `status='completed'`, non-null `started_at` and `completed_at`, and non-null object `output_json`.
2. Both input and output contain the supported `__resume.schema_version` markers.
3. The stored stage fingerprint matches a freshly recomputed fingerprint using the current effective inputs/configuration and currently selected dependency outputs.
4. The worker build and stage implementation versions match.
5. The output, component-execution, artifact-manifest and domain-projection hashes match their persisted content.
6. Every artifact passes the resolver/integrity checks.
7. Any external-data freshness policy is still valid.
8. The stage has no unresolved review and no incompatible terminal/partial state.

The following are never reusable: `NULL`/non-terminal, `needs_review`, `blocked`, `failed` or `skipped` attempts; missing outputs; unknown fingerprint versions; incomplete metadata; and any artifact that fails integrity validation.

When a stage is incompatible:
- Recompute that stage and its transitive dependents.
- Keep compatible independent branches.
- Insert a new stage-run attempt; never mutate or delete the prior attempt.
- Link new source/evidence/test rows to the new attempt.
- Downstream stages read only the selected attempt IDs and their outputs, never a mixture of old and new attempts.

The stage input snapshot is immutable. The output marker and terminal stage event are written atomically. If the worker cannot determine whether an output or artifact is compatible, it treats it as incompatible.

## 7. Freshness and browser side-effect rules

### External source freshness

Documentation discovery and managed OAuth lookup are externally mutable. Their effective configuration must record an explicit `freshness_max_age_seconds` and the relevant retrieval/observation timestamp, plus a policy version.

- Reuse only while the recorded result is within that explicit maximum age.
- Hashes/revisions must still match.
- Missing freshness policy, timestamp, source revision or content hash means re-fetch; do not assume indefinite freshness.
- Negative outcomes such as inaccessible sources also require a bounded freshness policy before reuse.

No universal TTL is invented here. The value is part of the stage's resolved configuration and therefore part of its fingerprint.

### Browser execution safety

Browser tests may mutate external state. Each test must declare its execution effect and repeatability in its effective test plan.

- Reuse a completed browser result only when the test plan, target environment, fixture version, browser/runtime and network policy match and its explicit freshness window has not expired.
- Re-execute only tests explicitly classified as read-only or idempotent/retry-safe.
- If cleanup is required, cleanup must be verified before re-execution.
- Unknown or non-idempotent side effects must not be repeated automatically.
- If an incompatible browser stage contains a test that cannot safely be re-executed, FastAPI preflight must reject with the existing `run_not_resumable` conflict before returning HTTP 202 when that condition is detectable from the persisted plan. If the unsafe condition is discovered only after acceptance, the worker must stop before repeating the side effect and follow the existing sanitized failure or human-review lifecycle; it cannot retroactively return HTTP 409.

## 8. Guide publication is a special idempotency boundary

The existing `oauth_publish_guide` function validates and inserts a new immutable `oauth_guide_versions` row on each successful call; it has no same-source-run idempotency check.

Therefore:

1. Before publication, query guide versions for the current `source_run_id`.
2. If none exists, publish once, in the same transaction as the publication-stage completion and corresponding lifecycle event.
3. If exactly one exists, verify that its source run and investigation match, its stored JSON has the required 18 properties, its application/run metadata are correct, and its stored `content_hash` matches a database recomputation over PostgreSQL JSONB text. Reconcile it as already published; do not call `oauth_publish_guide` again. If the latest publication-stage attempt is incomplete, create a new publication-stage attempt whose result references that existing guide version, then complete the stage without invoking the publication function.
4. If more than one exists, or the existing row fails any integrity/validation check, fail closed with `run_not_resumable` and do not publish another version.

This permits a resume to finish run lifecycle bookkeeping after a publication transaction already committed, without creating a duplicate guide version. It preserves the existing immutable guide contract and adds no database uniqueness constraint.

## 9. API 10 preflight versus worker validation

API 10 remains a short database transaction and returns HTTP 202 when the run is accepted. It must not perform external fetches, launch Playwright or download large artifacts in the request handler.

- **FastAPI preflight:** lock the latest run; apply the already-approved state/idempotency/review checks; verify that the stage history and compatibility markers are structurally readable; reject known unsafe/non-repeatable side-effect cases; append the resume request and queue the same run atomically.
- **Worker authoritative validation:** after claiming the run under the current lease, recompute fingerprints, freshness, domain projections and artifact content integrity before consuming any prior output. Recompute incompatible stages and dependents; reuse only proven-compatible stages.
- If a required artifact is missing/corrupt or a stage is not safely repeatable, the worker must not consume it. It must either recompute safely, route the run through the existing human-review lifecycle where intervention is appropriate, or fail the run using the existing sanitized failure lifecycle. `run_not_resumable` is an HTTP 409 available to FastAPI only when the incompatibility is known during preflight; a worker discovering a problem after HTTP 202 cannot retroactively return HTTP 409.

The worker is authoritative for actual artifact bytes because API 10 must remain a bounded request path. This two-step validation does not weaken the fail-closed reuse rule.

## 10. Same-run resume versus retry

### Resume

- Preserve the same run ID and run number.
- Reuse only compatible completed stage attempts from this same run.
- Reuse immutable artifacts only through the registered resolver and content-hash checks.
- Keep previous attempts and their domain records as history.
- Recompute incompatible stages and dependent stages using new attempts.

### Retry

- Create a new run ID and run number, as already approved.
- Do not reuse previous run stage outputs, stage-run records, source/evidence/test rows or artifact references in this version.
- Start the nine-stage pipeline fresh and create new run-scoped records.
- Cross-run content-addressed artifact reuse may be considered later only with a separate provenance/ownership contract. The existing statement that retry may reuse compatible artifacts is permissive, not a requirement; this v1 proposal deliberately chooses zero cross-run reuse.

## 11. Legacy records and migration behavior

Existing stage attempts created before this contract will not have the `__resume` metadata. They are not eligible for reuse.

- A legacy completed stage is treated as incompatible and rerun.
- Its old output/artifacts/domain rows remain untouched for audit.
- Its dependent stages are rerun according to the dependency graph.
- If a legacy browser test cannot safely be repeated, reject same-run resume rather than repeat an unknown side effect.
- New stage attempts created after implementation must always persist the versioned input/output markers.

No migration is required. The existing JSONB columns are sufficient. No SQL grants or RLS policies need to change for these markers; artifact status is updated through the existing event/function path.

## 12. Required tests before enabling reuse

At minimum:

1. Canonical JSON shared vectors: key order, array order, null versus omitted, Unicode, numeric values, NaN/Infinity rejection.
2. Identical input/config/build/dependencies produce identical stage fingerprints.
3. Change each meaningful input, config, worker build, stage version, model ID, prompt/schema version or dependency output and verify the fingerprint changes.
4. Verify secret values never enter snapshots; secret-reference version changes do affect the fingerprint.
5. Verify each stage dependency edge and transitive invalidation.
6. Verify an independent branch remains reusable when an unrelated branch changes.
7. Verify only the latest attempt is considered; no fallback to an older completed attempt.
8. Verify non-completed statuses, null output, missing markers and unknown marker versions are not reusable.
9. Verify output, component-execution, domain-projection and artifact-manifest tampering is detected.
10. Verify source/evidence/test rows are selected only by the chosen stage-run ID and old attempt rows are never mixed into new output.
11. Verify every artifact type has a resolver; unknown types fail closed.
12. Verify missing, duplicate, unvalidated, rejected, expired, inaccessible and hash-mismatched artifacts cannot be reused.
13. Verify explicit freshness expiry invalidates documentation and managed OAuth results; missing TTL never implies indefinite freshness.
14. Verify browser tests with unknown/non-idempotent side effects cannot be repeated automatically; cleanup-required tests need verified cleanup.
15. Verify same-run resume reuses compatible outputs without rewriting prior attempts.
16. Verify incompatible stage causes only its dependent stages to rerun.
17. Verify guide publication is not repeated when one valid guide version already exists for the source run.
18. Verify multiple/mismatched/corrupt guide versions block resume and do not create another version.
19. Verify API10 same-key/same-hash replay remains exact and same-key/different-hash remains 409 regardless of later stage progress.
20. Verify worker lease fencing prevents stale workers from validating or consuming artifacts.
21. Verify API 10 handler remains bounded and does not fetch URLs, launch browsers or download artifact bodies.
22. Verify retry creates a fresh run and performs no cross-run output/domain/artifact reuse.

These are future application/runtime tests. Existing PostgreSQL 17 API 10 smoke/concurrency tests do not cover this compatibility algorithm.

## 13. Approval record

The user explicitly approved this API 10 application-level compatibility algorithm on 2026-12-07, including:


The approval freezes the documented contract, not its implementation. Required implementation tests are specified in `docs/api10_compatibility_implementation_test_plan.md`. No application implementation, schema migration, shared Supabase change, merge or deployment is authorized by this approval.
