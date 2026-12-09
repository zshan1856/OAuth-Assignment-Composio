> **Security amendment — API 10 (2026-12-09):** This document is subject to and MUST be read with [the Anonymous Capability Access Contract](anonymous_capability_access_contract.md). That contract supersedes any earlier statement here that describes this operation as public, unauthenticated, globally readable, or lacking user/workspace isolation. This operation requires the workspace management capability and must verify the path investigation and every nested review/run identifier against that workspace before any read or mutation. The security amendment changes authorization requirements only; preserve this document's request/response validation and domain-specific rules unless the capability contract explicitly states otherwise.

---

# API 10 — Explicit same-run resume contract

Status: **Approved API 10 database/API and eligibility contract.** Migration 004, API 10 smoke tests, concurrent resume tests and rollback passed in disposable PostgreSQL 17 CI Run #45; the earlier consolidated documentation revision passed PostgreSQL 17 CI Run #78, and the cross-contract revision at commit `7b90c35d2ee11319f703b9acf35cddd92a3e2b7d` passed PostgreSQL 17 CI Run #83. Later wording-only documentation updates did not change SQL or application code; no shared Supabase database was changed. The user approved HTTP 202, the resume eligibility mapping, and the deterministic fingerprint/artifact-reuse algorithm on 2026-12-07. The approved algorithm is documented in `docs/api10_resume_compatibility_and_artifact_reuse.md`; implementation and runtime validation remain outstanding. No shared Supabase database was changed.

## Frozen public contract

Endpoint:

\`POST /api/v1/investigations/{investigation_id}/runs\`

Request:

\`\`\`json
{"execution_mode":"resume"}
\`\`\`

Required header: \`Idempotency-Key\`.

Successful resume and retry requests return **HTTP 202 Accepted**. The request accepts/queues execution for asynchronous worker processing; 202 does not mean the run has completed.

The response retains the existing run identity:

\`\`\`json
{
  "investigation_id": "UUID",
  "run_id": "UUID",
  "run_number": 1,
  "execution_mode": "resume",
  "status": "queued",
  "created_at": "ISO-8601 timestamp"
}
\`\`\`

No public endpoint, event type, table, or callable \`oauth_*\` runtime function is added.

## Database capability added by Migration 004

The existing \`private.oauth_investigation_runs\` table receives:

- \`resume_requests JSONB NOT NULL DEFAULT []\`
- A JSON-array check constraint.
- One RLS UPDATE policy for \`oauth_api\`.
- Column-level SELECT/UPDATE grants for the resume path.
- An internal BEFORE UPDATE trigger guard.

Each accepted resume record contains exactly:

- \`idempotency_key\`: client-supplied key.
- \`request_hash\`: SHA-256 hash of the canonical request body.
- \`response_json\`: the exact six-field public response.
- \`accepted_at\`: timestamp at which the resume was accepted.

The array is append-only. Previously accepted entries cannot be edited, reordered, removed, or overwritten. Duplicate keys are rejected by the database guard and must be handled as replays by FastAPI.

The API can update only:

- \`execution_mode\`
- \`status\`
- \`available_at\`
- \`completed_at\`
- \`updated_at\`
- \`resume_requests\`

It cannot update worker identity, lease timestamps, lease generation, claim count, event sequence, run identity, error details, or protected metadata. The trigger independently checks these invariants.

The five existing callable \`oauth_*\` functions remain unchanged. The new trigger guard is an internal trigger function, not an RPC or API endpoint.

## FastAPI resume transaction

All steps below must run in one PostgreSQL transaction.

1. Validate the exact request model and required \`Idempotency-Key\`. Reject unknown request fields.
2. Canonicalize the request body and calculate its SHA-256 request hash.
3. Find the latest run for the investigation and lock that run row with \`SELECT ... FOR UPDATE\`.
4. Check the idempotency key before checking current run status:
   - Same key and same hash: return the stored \`response_json\` unchanged.
   - Same key and different hash: return HTTP 409.
   - If the key exists in another run-level idempotency record or another resume history entry for this investigation, apply the same hash/replay-or-conflict rule.
5. Validate resume eligibility:
   - The selected run is still the latest run.
   - Its status is \`failed\`.
   - Its persisted failure is classified \`retryable=true\`.
   - No unresolved investigation-level or stage-level human review exists.
   - No other execution is active.
   - Existing completed stage outputs/artifacts are present and pass the resume validity checks.
   - The original submitted input and relevant stage configuration still match the persisted execution snapshot.
6. Construct the exact public response. Append one record to \`resume_requests\`.
7. Update the same row to \`execution_mode='resume'\`, \`status='queued'\`, \`available_at=now()\`, and \`completed_at=NULL\`. Preserve the existing \`run_id\`, \`run_number\`, attempt history, stage history, event sequence, and prior resume records.
8. Commit. Return the persisted response.
9. The existing worker claim function claims the queued run, rotates its lease generation, and continues the same run. New stage attempts receive new stage-run records. The worker emits the existing \`investigation.started\` event with \`execution_mode='resume'\`; no new event type is introduced.

The partial unique index on active runs is the final database protection against two competing executions. The row lock serializes requests against the same run. A losing incompatible transition returns HTTP 409 using `active_run_exists` when another active run blocks the operation, or `run_not_resumable` when the selected run's state/eligibility is incompatible. Missing investigation returns 404 `investigation_not_found`; malformed request/path/header input returns 422 `validation_error`. Unexpected failures use 500 `internal_error`; known temporary service failures may use 503 `service_unavailable`.

## Database-enforced safeguards

Migration 004 independently rejects:

- Any API update that does not append exactly one resume record.
- A transition other than failed → queued with \`execution_mode='resume'\`.
- A failure not classified as retryable.
- A run that is not the latest run for its investigation.
- Any unresolved review.
- Changes to prior resume history.
- Reuse of an idempotency key already present in this investigation's run or resume history.
- A response that does not match the run identity and frozen public response shape.
- Changes to worker-owned or protected run fields.

RLS and column grants restrict the API role. The trigger is an additional integrity guard, not a replacement for RLS.

## Retry remains distinct

`execution_mode='retry'` creates a new run with a new `run_id` and incremented run number. The prior run remains unchanged. In v1, retry performs no cross-run reuse of stage outputs, stage-run records, source/evidence/test rows or artifact references; it starts the nine-stage pipeline fresh. The existing run INSERT grant, per-investigation idempotency uniqueness, run-number uniqueness, and one-active-run index support this path. FastAPI must serialize run-number allocation by locking the current latest run before inserting.

## Approved eligibility mapping (user approval recorded 2026-12-07)

The source contracts distinguish explicit resume, automatic expired-lease recovery, and human-review resumption. The user-approved mapping below resolves how each run status is handled by API 10:

| Existing state | API 10 resume handling |
|---|---|
| \`failed\` with \`last_error.retryable=true\`, latest run, no pending review | Eligible, subject to artifact/input validation |
| \`failed\` with \`retryable=false\` or missing classification | Reject |
| \`running\` with a valid lease | Reject; already executing |
| \`running\` with an expired lease | Existing worker claim function reclaims automatically; no API transition |
| \`needs_review\` with pending review | Reject; use API 9 |
| \`needs_review\` after review response | Existing review-resumption marker and worker claim path |
| \`partial\` | Use explicit retry if otherwise eligible; do not convert the same run to resume |
| \`completed\` or \`cancelled\` | Reject |

This status mapping is approved and frozen. A failed run is eligible for same-run resume only when it is the latest run, `last_error.retryable=true`, no unresolved review exists, and the input/artifact compatibility checks pass. Expired leases are recovered by the worker claim path, human review uses API 9 and its existing continuation path, and partial runs use retry rather than same-run resume.

## Remaining application-level requirement

The database can verify run state and pending-review state, but it cannot independently determine whether every stage artifact remains semantically valid for the current source inputs and configuration. FastAPI/worker code must validate persisted stage input snapshots and artifact references before reusing them. The user-approved fingerprint fields, stage dependency graph, artifact integrity/reuse algorithm, freshness rules, browser side-effect safeguards and guide-publication reconciliation are documented in `docs/api10_resume_compatibility_and_artifact_reuse.md`. Both the eligibility mapping and compatibility algorithm are approved; implementation and runtime tests remain outstanding.

## Approved compatibility algorithm contract

See `docs/api10_resume_compatibility_and_artifact_reuse.md`. Its fingerprint, stage dependencies, artifact resolver/integrity, freshness/side-effect and publication-reconciliation rules are user-approved. Do not treat approval as evidence of implementation; all required runtime and adversarial tests remain outstanding.

## Validation and deployment boundary

- This deliverable freezes the database/API contract only; FastAPI and worker implementation has not started.
- The approved shared error registry and all endpoint status mappings are in `docs/error_registry_http_status_matrix.md`.
- Migration 003 remains unchanged.
- Migration 004 must run only after Migration 003 in the disposable PostgreSQL 17 validation workflow.
- The workflow applies Migration 004, runs schema/security assertions, API 10 smoke tests, concurrency tests, existing runtime tests, then rolls back Migration 004 before Migration 003.
- No shared Supabase project has been modified.
- Do not apply Migration 004 to the shared Supabase project until the CI workflow passes and the migration is reviewed.
