# Phase A.4.2 — Consolidated Implementation Contract

Status: **Operational/security policy baseline approved on 2026-12-07, with capacity and platform-retention verification explicitly deferred.** Approval is recorded for API 1 URL/input/SSRF policy, API 4, API 5 including its public event projection/redaction policy, API 11 health/version/exposure policy, API 10 eligibility and deterministic compatibility/reuse, the stable error-code registry and endpoint HTTP status matrix, rate limits/HTTP 429, production CORS/browser-origin policy, request body/query limits, timeout budgets, the worker concurrency baseline, secrets provisioning/rotation, structured logging/30-day ordinary-log retention target, and synthetic-only public prototype data restrictions. The exact worker replica count and queue saturation cap are deferred pending Railway capacity inspection and synthetic load testing. Actual Railway log-retention capabilities and telemetry destination are deferred pending verification. Implementation and runtime tests remain outstanding.

This is an implementation contract for the WeWeb-facing FastAPI API and the separate Python worker. It is not application code and does not authorize a shared Supabase migration, merge, or deployment.

## 1. Frozen architecture and scope

The approved architecture remains:

- WeWeb frontend.
- Python/FastAPI public API service.
- Separate Python worker service.
- Supabase PostgreSQL as the durable source of truth.
- OpenAI for AI-supported analysis and structured outputs.
- Playwright for browser-based investigation/testing.
- PostgreSQL-backed durable run queue; no external queue is introduced.
- Supabase Broadcast for UI updates. Durable event history remains in PostgreSQL.
- Railway hosting for API and worker services.

Frozen counts:

| Element | Frozen count |
|---|---:|
| OAuth database tables | 9 |
| Callable `private.oauth_*` functions | 5 |
| Public API operations | 11 |
| Investigation stages | 9 |
| Event types | 38 |
| Persisted event envelope fields | 14 |
| Published guide root properties | 18 |

No new table, callable database function, public endpoint, event type, investigation stage, or event envelope field is introduced by Phase A.4.2.

The prototype has no end-user account/ownership model. Migration 003 intentionally grants public-read access to the `oauth_api` role. Do not describe investigation history as private or user-owned. The API role is a backend database role, not a browser credential. WeWeb must call FastAPI; it must never receive database role credentials, worker credentials, lease capabilities, or provider secrets.

## 2. Database contract

### 2.1 Nine tables

All objects are in the existing `private` schema.

| Table | Responsibility | Main persisted data |
|---|---|---|
| `oauth_applications` | Canonical app identity | UUID, canonical/normalized names, unique verified `identity_key`, domain, URLs, Composio toolkit slug, aliases JSONB, metadata JSONB |
| `oauth_investigations` | User-submitted investigation request | Nullable canonical `application_id`, original `submitted_input`, parsed `submitted_url`, `scenario_input` JSONB, creation idempotency key/hash/response snapshot, timestamps |
| `oauth_investigation_runs` | Durable execution/run state and queue | Investigation FK, run number, execution mode, status, availability, attempts, worker/lease fields, event sequence, idempotency and response snapshot, start/end times, last error, metadata |
| `oauth_investigation_stage_runs` | Stage attempt history | Run FK, stage name, attempt number, nullable status, input/output JSONB, component executions JSONB, artifacts JSONB, review state JSONB, error, timestamps |
| `oauth_investigation_events` | Append-only event stream | 14-field event envelope, per-run sequence, trace/causal links, payload/artifact refs/error/metadata, mandatory idempotency key |
| `oauth_guide_sources` | Retrieved/discovered source records | Investigation/run/stage links, URLs, authority, retrieval state, HTTP status, content hash/excerpt, metadata |
| `oauth_evidence_claims` | Evidence-backed claims | Investigation/run/stage/test links, claim text/key, contradiction group, evidence level, confidence, verification, source refs JSONB |
| `oauth_test_runs` | Browser test planning/execution | Investigation/run/stage links, test identity/type/status, plan/result/assertions/artifacts/browser metadata/error/timestamps |
| `oauth_guide_versions` | Immutable published guides | Investigation/source-run links, version, schema version, complete `guide_json` JSONB, readiness score/breakdown, content hash, published timestamp |

All JSONB fields must be validated at the application boundary according to their respective schemas. Preserve unknown/uncertain information rather than inventing it. Published guide JSON is immutable after publication.

### 2.2 Five callable database functions

| Function | Caller | Purpose |
|---|---|---|
| `oauth_claim_next_run(p_worker_id, p_lease_duration_seconds)` | `oauth_worker` | Atomically claim queued, expired-running, or eligible review-paused run; return lease generation, expiry and one-time capability |
| `oauth_renew_run_lease(p_run_id, p_worker_id, p_lease_generation, p_lease_capability, p_lease_duration_seconds)` | `oauth_worker` | Renew only the current, unexpired, correctly fenced lease |
| `oauth_append_event(p_event, p_worker_id, p_lease_generation, p_lease_capability)` | `oauth_api` for `investigation.created`; `oauth_worker` for worker events | Validate event envelope, enforce role/lease rules, allocate per-run sequence, enforce idempotency, project lifecycle state |
| `oauth_publish_guide(...)` | `oauth_worker` | Validate and atomically publish immutable guide JSON/version and publication event |
| `oauth_respond_to_review(p_investigation_id, p_review_id, p_action, p_response, p_idempotency_key, p_request_hash)` | `oauth_api` | Lock run then stage, validate/resolve or dismiss review, persist response snapshot and event atomically |

The precise function signatures in Migration 003 and Migration 006 are authoritative. No other SQL function may be exposed as a new callable API/RPC in this phase. Migration 004's trigger guard is internal and is not a callable API function.

### 2.3 Role and privilege boundary

- `oauth_api`: public API backend database role. It can create investigations and initial queued runs, read public prototype data through the approved grants, call API-owned functions, and perform the narrow API 10 resume update. It cannot write canonical applications, worker execution state, events directly, or published guides directly.
- `oauth_worker`: separate worker database role. It claims/renews runs, and may write only within a current valid fenced lease. It cannot directly insert/update events or published guides; those writes go through controlled functions.
- `oauth_function_owner`: NOLOGIN owner for SECURITY DEFINER functions and the narrow review-state view. It is not used by application connections.
- Do not use Supabase `service_role` as a shortcut for either runtime service.
- API reads of runs must use explicit permitted columns. Never use `SELECT r.*` under `oauth_api`; worker identity, lease timestamps, lease generation, capability digest and protected metadata are not public API fields.
- Investigation-level review JSON is read through `private.oauth_investigation_run_review_state`, not the protected full run metadata column.

### 2.4 Run, stage and lease semantics

Run statuses: `queued`, `running`, `needs_review`, `completed`, `partial`, `failed`, `cancelled`.

Execution modes: `initial`, `resume`, `retry`. API 1 creates `initial`; API 10 accepts only `resume` or `retry`.

Stage statuses: `NULL`, `completed`, `needs_review`, `blocked`, `failed`, `skipped`. A NULL stage status is intentional for a non-terminal attempt. `started_at IS NOT NULL` identifies a started attempt; do not invent a persisted `running` stage status.

Stage order:
1. `application_resolution`
2. `documentation_discovery`
3. `managed_oauth_lookup`
4. `evidence_extraction`
5. `test_planning`
6. `browser_execution`
7. `guide_composition`
8. `guide_validation`
9. `guide_publication`

A stage retry creates a new stage-run attempt; prior attempts remain. Run retry creates a new run number and run UUID. Same-run resume preserves run identity and all history.

Worker leases are fenced by run ID, worker ID, lease generation, expiry and a one-time capability whose SHA-256 digest is stored in protected run metadata. The claim function returns the raw capability only to the worker. Lease durations accepted by the database function are 30–3600 seconds. Expired leases cannot be renewed; the claim function reclaims expired-running runs and rotates lease generation/capability. A stale worker must not continue writes.

### 2.5 Transaction rules

- API 1: investigation insert, initial run insert, exact creation-response snapshot, and `investigation.created` event must commit atomically.
- API 9: review state update, event append/sequence allocation, and exact eight-field API response snapshot must commit atomically.
- API 10: lock selected latest run, check idempotency/eligibility, append resume request record and update same run atomically. Retry insertion and run-number allocation must be serialized per investigation.
- Worker: each unit of work that changes a domain row and emits its corresponding event must perform those writes in the same PostgreSQL transaction. `oauth_append_event` allocates the authoritative sequence in that transaction. The function does not replace repository writes to source/evidence/test tables.
- Guide publication: immutable guide version and publication state/event are committed atomically through the existing publication function.
- PostgreSQL functions do not COMMIT; the application owns transaction boundaries.

## 3. Event contract

### 3.1 Exact 14-field envelope

Every persisted event has exactly these fields:

1. `event_id`
2. `event_version`
3. `event_type`
4. `event_timestamp`
5. `run_id`
6. `trace_id`
7. `stage_run_id`
8. `parent_event_id`
9. `sequence_number`
10. `producer`
11. `payload`
12. `artifact_refs`
13. `error`
14. `metadata`

`producer` has exactly `producer_type`, `producer_name`, `producer_version`. `producer_type` is one of `orchestrator`, `ai_agent`, `deterministic_service`, `browser_automation`.

`artifact_refs` is an array of objects with an artifact UUID and artifact type; optional schema version and relationship are supported. The relationship enum is `input`, `output`, `related`.

Persisted events require `metadata.idempotency_key` and a matching top-level `idempotency_key` column. Event sequence is allocated by the database; the incoming envelope uses sequence sentinel 1 and that sentinel is not persisted as authoritative order. Event idempotency replay must reuse the original event ID/timestamp; a reused key with different logical content conflicts.

### 3.2 Event taxonomy (38)

- Investigation: `investigation.created`, `investigation.started`, `investigation.needs_review`, `investigation.completed`, `investigation.partial`, `investigation.failed`, `investigation.cancelled`.
- Stage: `stage.started`, `stage.completed`, `stage.needs_review`, `stage.blocked`, `stage.failed`, `stage.skipped`.
- Component: `component.started`, `component.completed`, `component.failed`.
- Source: `source.discovered`, `source.retrieved`, `source.partially_retrieved`, `source.inaccessible`, `source.failed`.
- Evidence: `evidence.claim_created`, `evidence.claim_updated`, `evidence.claim_conflict_detected`.
- Test: `test.started`, `test.completed`, `test.failed`, `test.skipped`.
- Artifact: `artifact.created`, `artifact.validated`, `artifact.rejected`.
- Review: `review.required`, `review.completed`, `review.dismissed`.
- Operational: `investigation.warning`, `investigation.error`, `execution.retry_scheduled`, `execution.retry_started`.

Important limitation: the current SQL candidate explicitly documents that 20 of the 38 event types do not yet have complete source-recovered nested payload schemas. It enforces the exact envelope plus source-grounded partial payload invariants. The user-approved safe deferral records this baseline without inventing missing semantics or tightening Migration 003. Do not claim all 38 semantic payload schemas are complete. Before enabling each FastAPI/worker producer path, define and test its actual payload schema against the implementation and representative fixtures. This approved deferral does not prevent Phase A.4.2 from recording the current source-grounded baseline; it prevents claiming complete semantic payload coverage or enabling unvalidated producer paths.

## 4. Public API inventory and contract status

The 11 approved route slots are unchanged:

| # | Method and path | Purpose | Contract status |
|---:|---|---|---|
| 1 | `POST /api/v1/investigations` | Create investigation and initial run | Approved in Blocker 2; request/idempotency details in §5 |
| 2 | `GET /api/v1/investigations` | List investigations | Approved in Blocker 5 |
| 3 | `GET /api/v1/investigations/{investigation_id}` | Investigation detail | Approved in Blocker 5 |
| 4 | `GET /api/v1/investigations/{investigation_id}/runs/latest` | Latest run and stage progress | Approved in this Phase A.4.2 decision |
| 5 | `GET /api/v1/runs/{run_id}/events` | Ordered run event history | Approved response, pagination and public projection/redaction policy; implementation and runtime redaction tests remain outstanding |
| 6 | `GET /api/v1/investigations/{investigation_id}/guide` | Latest published guide metadata | Approved in Blocker 4 |
| 7 | `GET /api/v1/investigations/{investigation_id}/guide-versions` | Published guide version history | Approved in Blocker 4 |
| 8 | `GET /api/v1/guide-versions/{guide_version_id}` | Exact published guide JSON | Approved in Blocker 4 |
| 9 | `POST /api/v1/investigations/{investigation_id}/reviews/{review_id}/response` | Complete/dismiss human review | Approved in Blocker 3 |
| 10 | `POST /api/v1/investigations/{investigation_id}/runs` | Explicit resume or retry | Database/API contract, eligibility and deterministic compatibility/reuse algorithm approved; implementation and runtime tests outstanding |
| 11 | `GET /api/v1/health` | API liveness/readiness | Approved: installed package metadata version; public minimal endpoint; detailed contract in `docs/api11_health_version_exposure_contract.md` |

No API is implemented yet. API 4, API 5 (including its 14-field public projection and redaction policy) and API 11 have approved response/behaviour contracts; this does not mean the API services have been implemented.

## 5. Approved write API contracts

### 5.1 API 1 — Create investigation

`POST /api/v1/investigations`

Request fields:
- `application_input`: required submitted application name or URL.
- `scenario_description`: optional scenario context.
- `Idempotency-Key`: required header.

The database stores the original application input in `submitted_input`, parsed URL when applicable in `submitted_url`, and scenario context in `scenario_input` JSONB. Canonical application identity is initially unresolved: response includes `application_id: null`. API 1 must not create a provisional canonical application.

Successful creation response retains exactly: `investigation_id`, `application_id`, `run_id`, `trace_id`, `investigation_status`, `run_number`, `created_at`. Creation status is HTTP 201. The initial run has `execution_mode='initial'` and `status='queued'`.

Same key + same canonical request hash returns the exact stored creation-time response snapshot, including null `application_id`, even after worker identity resolution. Same key + different hash returns HTTP 409. Investigation, initial run, response snapshot and creation event are atomic. FastAPI generates the investigation/run UUIDs before INSERT; Migration 005 supplies narrow INSERT(id) grants to `oauth_api`.

The worker's existing `application_resolution` stage establishes identity, creates/reuses the canonical application, and links the investigation. Ambiguous identity uses the existing `application_identity` human-review path. Verified identity key uniqueness protects canonical duplicates; fuzzy name alone is not proof.

The approved input and outbound-fetch policy is specified in `docs/api1_application_identity_contract.md` under **Approved input, URL normalization and SSRF policy**. It freezes: `application_input` at 2,048 characters; `scenario_description` at 4,000 characters; API 1 JSON body at 8 KiB; explicit HTTPS-only fetchable URLs; rejection of explicit HTTP, other schemes, user information, IP-literal hosts and non-443 ports; scheme-less input treated as an application name; DNS validation of all answers; connection pinning to validated addresses; per-hop redirect validation (maximum five); browser-wide egress enforcement; 15-second request timeout; 60-second source-fetch budget; 10 MiB response limit; supported-content-type allowlisting; and sanitized error/log handling. These are approved contract requirements, not implemented runtime controls. Public request-time validation and URL-policy errors use the approved `validation_error` / HTTP 422 mapping in `docs/error_registry_http_status_matrix.md`.

### 5.2 API 9 — Review response

`POST /api/v1/investigations/{investigation_id}/reviews/{review_id}/response`

Required `Idempotency-Key`. Exact request has only `action` and `response`. `action` is `complete` or `dismiss`; complete requires a response object with exactly `submitted_inputs` (string-to-string map) and non-empty `resolution_summary`; dismiss requires JSON null. Extra fields are forbidden.

Only stored `single_select` review inputs are supported. Required keys must be supplied; unknown keys and values outside stored options are rejected. Input definitions are server-owned. `resolution` and `decision` are derived by FastAPI and independently checked by PostgreSQL. Empty input definitions cannot be completed but may be dismissed.

The database function locks run then stage. First valid response wins. Invalid requests do not mutate review state, append an event or consume the idempotency key. Same key + same hash replays the exact persisted response; same key + different hash is 409; a different key after resolution is 409; reviews cannot be reopened. Dismissal records fixed `user_cancelled` semantics.

HTTP 200 success has exactly eight top-level fields: `investigation_id`, `review_id`, `review_state`, `recorded_at`, `event_id`, `sequence_number`, `investigation_status`, `latest_run`. The nested latest_run has exactly six fields: `run_id`, `run_number`, `status`, `last_sequence_number`, `started_at`, `completed_at`. Exact response is persisted atomically.

Known status mapping: 422 malformed/unsupported/invalid stored review input; 409 idempotency conflict or already resolved; 404 review not found; 403 wrong database caller role; 500 unexpected failure with transaction rollback. Public error code strings use the existing registry; do not invent new stable codes in this consolidation.

### 5.3 API 10 — Explicit resume/retry

`POST /api/v1/investigations/{investigation_id}/runs`

Required `Idempotency-Key`. Exact request: `{"execution_mode":"resume"}` or `{"execution_mode":"retry"}`; reject unknown fields and any other mode. `initial` is API 1 only.

Response has exactly six fields: `investigation_id`, `run_id`, `run_number`, `execution_mode`, `status`, `created_at`.

**Resume:** reuses the same latest run UUID and run number, preserves stage/event history, appends one immutable resume request record, transitions an eligible failed run to queued with mode resume, and reuses only completed stage outputs/artifacts that pass input/configuration compatibility checks. New stage attempts are created for work that must run again. Worker claim rotates lease generation/capability.

**Retry:** creates a new run UUID and incremented run number; preserves prior run history; starts the nine-stage pipeline fresh and performs no cross-run reuse of stage outputs, stage-run records, source/evidence/test rows or artifact references in v1. Run-number allocation is serialized by locking the current latest run. At most one active run per investigation remains enforced by the partial unique index. This is the approved API 10 compatibility contract.

Idempotency: same key + same canonical body hash replays exact stored response; same key + different hash returns 409. Resume records are append-only in `resume_requests`; retry uses the run idempotency columns. One active run per investigation is protected transactionally and by the database index. Human review cannot be bypassed.

**Approved eligibility mapping (user approval recorded 2026-12-07):**

| Latest run state | Approved API 10 behavior |
|---|---|
| `failed` with `last_error.retryable=true`, no unresolved review, and valid compatible artifacts/input snapshot | Resume eligible |
| `failed` with retryable false or missing classification | Reject resume |
| `running` with valid lease | Reject; already executing |
| `running` with expired lease | Worker claim function recovers automatically; do not call explicit resume |
| `needs_review` with pending review | Reject; resolve via API 9 |
| `needs_review` after review response | Existing review-resumption marker and worker claim path; not API 10 resume |
| `partial` | Use retry, not same-run resume |
| `completed` or `cancelled` | Reject |

Frozen eligibility rules: only a latest `failed` run with `last_error.retryable=true`, no unresolved review, and valid compatible artifacts/input snapshot is eligible for same-run resume. A missing/false retryable classification is not eligible. Valid-lease `running` runs are rejected; expired leases are recovered by the worker claim path. Pending review is handled through API 9; post-review continuation uses the existing review-resumption marker/worker claim path. `partial` uses retry, not same-run resume. `completed` and `cancelled` runs are rejected. Successful accepted resume/retry requests return HTTP 202; stable public error codes are frozen in `docs/error_registry_http_status_matrix.md`; deterministic fingerprints, stage dependencies, artifact integrity, freshness, browser repeatability and publication reconciliation are approved in `docs/api10_resume_compatibility_and_artifact_reuse.md`. Their implementation and runtime tests remain outstanding.

## 6. API 4 — Latest run read (approved contract)

Route: `GET /api/v1/investigations/{investigation_id}/runs/latest`.

Proposed HTTP 200 response:

```json
{
  "investigation_id": "UUID",
  "latest_run": {
    "run_id": "UUID",
    "run_number": 1,
    "execution_mode": "initial",
    "status": "running",
    "started_at": "ISO-8601 timestamp or null",
    "completed_at": "ISO-8601 timestamp or null",
    "last_event_sequence": 12,
    "current_stage": "documentation_discovery or null"
  },
  "stage_progress": [
    {
      "stage_name": "application_resolution",
      "attempt_number": 1,
      "status": "completed or null or another stored stage status",
      "started_at": "ISO-8601 timestamp or null",
      "completed_at": "ISO-8601 timestamp or null"
    }
  ]
}
```

Proposed rules:
- Select greatest `run_number` for the investigation.
- `latest_run` is null and `stage_progress=[]` when the investigation exists but has no run.
- 404 `investigation_not_found` if the investigation does not exist.
- `stage_progress` contains only latest run attempts, one latest attempt per stage, sorted in frozen pipeline order.
- Preserve nullable stage status; do not synthesize `running`.
- `current_stage` is the earliest pipeline stage whose latest attempt has `started_at IS NOT NULL` and `status IS NULL`; otherwise null.
- Do not expose raw stage input/output, worker/lease fields, raw errors, or event history. API 3 already provides a high-level duplicate view; API 4 is the run-centric detail route.

Database projection: `oauth_investigations` for existence, `oauth_investigation_runs` for latest run, `oauth_investigation_stage_runs` for stage progress. Explicit columns only; API role grants already support these fields. No callable function required.

Frozen decisions: API 4 returns only the current latest run; it does not accept a run identifier/history option. When the investigation exists but has no run, return `latest_run: null` and `stage_progress: []`. Do not add a run error summary. No pagination/filter is provided.

## 7. API 5 — Run event history (approved contract)

Route: `GET /api/v1/runs/{run_id}/events`.

Proposed query:
- `after_sequence`: integer, default 0, minimum 0.
- `limit`: integer, default 100, range 1–500.
- Unknown query parameters rejected.
- Ascending persisted `sequence_number`; select rows strictly greater than `after_sequence`; bounded batches.

Proposed HTTP 200 response:

```json
{
  "run_id": "UUID",
  "events": [
    {
      "event_id": "UUID",
      "event_version": "1.0",
      "event_type": "stage.completed",
      "event_timestamp": "ISO-8601 timestamp",
      "run_id": "UUID",
      "trace_id": "UUID",
      "stage_run_id": "UUID or null",
      "parent_event_id": "UUID or null",
      "sequence_number": 13,
      "producer": {
        "producer_type": "deterministic_service",
        "producer_name": "stage-runner",
        "producer_version": "1.0"
      },
      "payload": {},
      "artifact_refs": [],
      "error": null,
      "metadata": {}
    }
  ],
  "pagination": {
    "after_sequence": 0,
    "limit": 100,
    "last_sequence_number": 13,
    "has_more": false
  }
}
```

Proposed rules:
- 404 `run_not_found` if the run does not exist.
- 422 `validation_error` for invalid UUID/query values.
- Return events in ascending persisted sequence order. `has_more` is true exactly when an additional event exists after the returned batch.
- Read-only; use `oauth_investigation_events` with bound parameters.
- API 5 is the event-history endpoint; API 3/4 do not embed raw event history.

**Security projection required:** the stored event envelope has 14 fields, but event `metadata` can contain `idempotency_key` and `request_hash`; do not blindly return internal idempotency metadata. Proposed public metadata removes `idempotency_key`, `request_hash`, and other explicitly internal keys while retaining safe producer/domain metadata. The `error` object must be a safe public error projection; do not expose stack traces, secrets, private URLs, raw provider responses or internal debugging details. Keep the event's 14 top-level field names, with sanitized metadata/error objects.

Database mapping: `oauth_investigation_events`; optionally verify run existence through `oauth_investigation_runs` using permitted columns. No callable function required.

Frozen decisions: `after_sequence` defaults to 0; `limit` defaults to 100 and is bounded from 1 to 500; retain the 14 top-level envelope field names; return events in ascending sequence order; sanitize metadata and error objects as described above. Remaining implementation detail: define and test the exact public metadata allowlist/denylist, safe error projection schema, and field-level payload redaction for source excerpts/browser artifacts before exposing the route publicly.

## 8. API 11 — Health (approved contract)

Route: `GET /api/v1/health`. No request body, query parameters or idempotency header.

Approved healthy response (HTTP 200):

```json
{
  "status": "healthy",
  "service": "oauth-investigation-api",
  "version": "1.0.0",
  "timestamp": "ISO-8601 timestamp"
}
```

Approved unhealthy response: HTTP 503 using the shared error envelope, with a generic safe readiness error. The health route must not disclose environment variables, hostnames, database connection strings, provider credentials, exception text or dependency internals.

Approved check scope:
- Liveness: API process/event loop is responsive.
- Readiness: required configuration is present and a lightweight PostgreSQL connectivity check succeeds.
- Do not call OpenAI or launch Playwright as part of health; those are external execution dependencies and should not make the API liveness probe slow.
- API health says nothing about worker health. Do not report worker healthy unless a separate worker heartbeat/health contract is approved; no new endpoint/table is proposed.

No table writes or callable database function. A read-only connection check is sufficient.

Frozen decisions (user-approved 2026-12-07): service identifier is `oauth-investigation-api`; readiness failure returns HTTP 503 using the shared safe error envelope; health checks required configuration and lightweight PostgreSQL connectivity only, and do not imply worker health; version comes from installed API package metadata with no Railway environment-variable override; missing/invalid package metadata prevents startup; endpoint is publicly reachable without application authentication and returns only the fixed minimal response or generic safe error envelope. Railway's API deployment healthcheck should use `/api/v1/health`; this does not provide continuous monitoring or establish worker health. Exact requirements and mandatory tests are in `docs/api11_health_version_exposure_contract.md`. Implementation and Railway configuration remain outstanding.

API 5's exact public event envelope, event-family payload allowlists, producer mapping, safe error projection, metadata/artifact suppression and mandatory redaction tests are specified in `docs/api5_run_event_history_redaction_contract.md`. The public projection always returns `metadata: {}` and `artifact_refs: []`; payloads are allowlisted by event type; stored error details and arbitrary producer strings are never passed through. The persisted 14-field event envelope and 38 event types remain unchanged.\n\n## 9. APIs 2, 3 and 6–8 — approved read contracts

The exact field-level schemas and derivation rules are maintained in:
- `docs/api2_3_investigation_read_contract.md`\n- `docs/api5_run_event_history_redaction_contract.md`
- `docs/api6_8_guide_read_contract.md`

Summary:
- API 2 lists newest-first, all matching rows by default (no default limit); optional status, literal substring q, and bounded keyset pagination.
- API 3 returns investigation detail, current application identity, latest-run summary, stage progress, pending reviews and a lightweight published-guide pointer.
- API 6 returns latest published-guide metadata, validation report/time and deterministic change summary.
- API 7 returns paginated version summaries, newest first; never embeds guide JSON.
- API 8 returns the exact immutable guide JSON as stored.
- API 2/3 do not return worker/lease fields, raw internal errors, idempotency hashes or full event history.
- The prototype read model is public, not user-private.

## 10. Guide JSON contract

The complete published guide is stored as JSONB in `oauth_guide_versions.guide_json`. The 18 root properties are:

1. `schema_version`
2. `application`
3. `scenario`
4. `managed_auth`
5. `overview`
6. `readiness`
7. `estimates`
8. `prerequisites`
9. `oauth_configuration`
10. `setup_steps`
11. `approval`
12. `blockers`
13. `agent_vs_human`
14. `testing`
15. `sources`
16. `evidence_summary`
17. `limitations`
18. `metadata`

The published JSON is immutable and is returned unchanged by API 8. API 6/7 expose metadata summaries, not the complete guide. Validation report is the successful `guide_validation` stage output for the guide's source run; `validated_at` is its completed timestamp. A published version row defines `guide_status='published'`. Change summary is derived by comparing the current guide JSON with the immediately preceding published version, excluding root metadata.

## 11. Idempotency and canonicalization

Approved idempotency scopes:
- API 1 investigation creation: investigation-level unique key + canonical request hash + exact response snapshot.
- API 10 run creation/retry: per-investigation run idempotency key/hash/response snapshot; same-run resume history is append-only in `resume_requests`.
- API 9 review response: review-state response idempotency record + event key/hash + exact API response snapshot.
- Worker event append: per-run unique event idempotency key + logical-content hash; exact replay returns original event ID/sequence.

For API request hashing, the established canonical JSON convention is UTF-8 JSON, sorted object keys, compact separators, Unicode preserved; UUIDs in hash input are lowercase canonical strings. Arrays preserve order. Explicit JSON null is distinct from omission. Reject NaN/Infinity. Idempotency key itself is not part of the request hash.

The API 10 and API 1 exact canonical hash input object schemas must remain endpoint-specific and be tested. Event hash behavior follows `oauth_append_event`: exclude sequence sentinel, preserve original event ID/timestamp on replay. Do not assume all four scopes hash identical envelopes.

## 12. Error contract

The shared public error envelope and approved stable code catalogue are defined in `docs/error_registry_http_status_matrix.md`. That document also defines the HTTP status matrix for all 11 existing endpoints. The five-field envelope remains unchanged: `code`, `message`, `details`, `retryable`, and `request_id`.

- Do not expose SQL error text, stack traces, provider secrets, raw browser traces, database internals, lease capabilities, private network addresses, DNS answers, internal URLs, or raw transport exceptions.
- The registry defines stable codes for validation, resource-not-found, idempotency conflict, review resolution conflict, run eligibility conflict, forbidden access, rate limiting, unexpected internal failure, and known temporary service unavailability.
- `rate_limited` uses HTTP 429, `retryable: true`, and an integer `Retry-After` header bounded from 1 to 3,600 seconds; the five-field error envelope is unchanged.
- `retryable` reflects whether retrying the same operation without changing input/state can reasonably succeed. 4xx responses are non-retryable except `rate_limited` (429), which is retryable after `Retry-After`; `service_unavailable` is retryable; `internal_error` is non-retryable by default.
- API 10 accepted resume/retry requests return HTTP 202 Accepted.
- API 9 retains its approved exact status mapping, including HTTP 500 for unexpected failures. No API 9 HTTP 503 mapping is added by this decision.

## 13. API-to-database mapping

| API | Read/write scope | Existing tables/functions |
|---|---|---|
| 1 Create | Write investigation, initial run, creation event and replay snapshot | `oauth_investigations`, `oauth_investigation_runs`, `oauth_append_event` |
| 2 List | Read list projection | `oauth_investigations`, `oauth_applications`, `oauth_investigation_runs`, `oauth_guide_versions` |
| 3 Detail | Read detail projection | API 2 sources plus `oauth_investigation_stage_runs`, `oauth_investigation_run_review_state` |
| 4 Latest run | Read latest run/stages | `oauth_investigations`, `oauth_investigation_runs`, `oauth_investigation_stage_runs` |
| 5 Events | Read ordered event history | `oauth_investigation_events`, optionally run existence from `oauth_investigation_runs` |
| 6 Latest guide metadata | Read guide + validation metadata | `oauth_investigations`, `oauth_guide_versions`, `oauth_investigation_stage_runs` |
| 7 Guide history | Read version summaries | `oauth_investigations`, `oauth_guide_versions`, `oauth_investigation_stage_runs` |
| 8 Exact guide | Read immutable JSON | `oauth_guide_versions`, `oauth_investigation_stage_runs` |
| 9 Review response | Write review state, response snapshot and event | `oauth_respond_to_review`, `oauth_investigation_runs`, `oauth_investigation_stage_runs`, `oauth_investigation_events` |
| 10 Resume/retry | Write same run or create new run | `oauth_investigations`, `oauth_investigation_runs` (including `resume_requests`), `oauth_investigation_stage_runs`, and the `oauth_investigation_run_review_state` view for investigation-level pending-review state |
| 11 Health | Process/config/DB readiness only | No domain table or callable function; optional read-only DB connectivity probe |

Worker domain writes:
- application resolution: `oauth_applications`, `oauth_investigations`, stage runs, events.
- source discovery/retrieval: `oauth_guide_sources` + corresponding events.
- evidence extraction: `oauth_evidence_claims` + corresponding events.
- test planning/browser execution: `oauth_test_runs`, evidence links where appropriate, and corresponding events.
- stage/component lifecycle: `oauth_investigation_stage_runs`, `oauth_append_event`.
- guide composition/validation/publication: stage outputs/artifacts and `oauth_publish_guide`.

All domain writes and corresponding events are transactionally coupled.

## 14. Implementation responsibilities

### FastAPI service

- Expose exactly the 11 routes in §4.
- Validate request/path/query input using strict Pydantic models; reject unknown fields/parameters where contract says exact.
- Own public API response construction and safe error mapping.
- Use a single database transaction for each atomic write flow.
- Never expose raw database credentials, internal error details, worker lease secrets or provider credentials.
- Use only `oauth_api` database credentials for API DB operations.
- Never perform long-running investigation work in request handlers. API 1 queues and returns; worker executes.
- API reads are bounded where their contracts define pagination; API 2 deliberately remains unbounded when limit is omitted as approved.

### Python worker

- Poll/claim only through `oauth_claim_next_run`; renew through `oauth_renew_run_lease`.
- Carry the returned lease capability only in protected worker process memory/transaction-local database context; never log or broadcast it.
- Verify lease ownership/fencing before writes; stop immediately after failed renewal/stale lease.
- Execute the nine stages in order, with explicit stage attempts and persisted input/output/artifacts.
- Use deterministic services for deterministic checks and structured-output AI calls for AI tasks; preserve provenance and uncertainty.
- Persist source/evidence/test domain rows and events atomically.
- Route unresolved ambiguity/required user input through the existing review flow.
- Compose and validate the 18-property guide before publication; publish through `oauth_publish_guide`.
- Never mark a stage complete until its output/domain writes/event commit atomically.
- Use durable PostgreSQL state as authority; Broadcast is a notification, not durable storage.

### WeWeb

- Calls FastAPI only; never calls private OAuth tables or SECURITY DEFINER functions directly.
- Uses API responses for investigation list/detail, latest run/stage progress, event history and guide/version views.
- Treats Broadcast as a refresh signal; refetches authoritative state from API.
- Supports review completion/dismissal via API 9 and explicit retry/resume via API 10.
- Does not store secrets or act as source of truth for investigation/guide state.

## 15. Security and operational constraints

**Approved policy baseline (2026-12-07)**

- Public prototype/history access remains in place; only synthetic/demo data may be submitted until an authentication and per-user ownership model exists. Guide JSON and investigation history must be treated as public.
- Dedicated API and worker database roles; no browser exposure of DB credentials; never use Supabase `service_role`.
- Worker lease capability fencing; no direct event/guide writes.
- Public read projections omit worker identity, lease secrets, capability digest, idempotency hashes, raw internal error JSON and unsafe event metadata.
- Bound SQL parameters; no dynamic SQL built from user input.
- No secrets in logs/events/guide JSON.
- Rate limits/HTTP 429, exact CORS origins, request/query resource limits, database/API/provider/browser/worker timeout budgets, one-run-per-worker-process concurrency baseline, secrets provisioning/90-day routine rotation, structured redacted logging with a 30-day ordinary-log retention target, and synthetic-only prototype data restrictions are approved in `docs/operational_security_policy_proposal.md`.

**Implementation/configuration still outstanding**

- Ingress/WAF rate-limit enforcement and monitoring.
- FastAPI/ingress CORS configuration and actual browser preflight/origin tests.
- Request body/query size enforcement and boundary tests.
- Database connection/lock/statement/transaction timeouts and API deadlines.
- Worker lease, provider retry, browser and overall-run timeout enforcement/tests.
- Worker implementation of one claimed run at a time per process and concurrency/lease-fencing tests.
- Railway secrets provisioning, separate `oauth_api`/`oauth_worker` credential setup, and tested rotation procedure.
- Structured log/telemetry implementation, redaction tests, access controls and 30-day retention configuration.
- WeWeb warnings and UI guardrails for synthetic/demo-only data.

**Explicitly deferred pending verification**

- Exact worker replica count and global queue saturation threshold. Do not assume two replicas or configure the previously suggested >100 queued threshold until Railway plan/resource limits and synthetic load tests establish safe capacity.
- Actual Railway log-retention/availability capability and final telemetry destination. The 30-day ordinary-log target is approved, but do not configure or claim platform retention until verified.
- Any future source-excerpt/browser-artifact public-read policy expansion must be separately reviewed; the already-approved API 5 event projection does not make the whole public read model private.

No operational approval introduces a table, callable function, endpoint, event type, investigation stage or event-envelope field.

## 16. Explicit unresolved items for Phase A.4.2 closure

1. API 1 URL validation/SSRF and input/resource limits are approved and documented; implementation and adversarial runtime tests remain outstanding.
2. The stable error-code registry and endpoint HTTP status matrices are approved; implementation-level mapping and tests remain outstanding.
3. The source-grounded 38-event persisted payload baseline is documented. User-approved safe deferral of unrecovered semantic schemas remains in force: retain current Migration 003 checks, do not invent fields or tighten SQL validation, and define/test producer schemas against actual producer implementations before enabling those paths.
4. API 5 public projection/redaction policy is approved; serializer/repository implementation and mandatory redaction/leakage tests remain outstanding.
5. API 11 version-source, response, exposure and readiness policy is approved; route implementation, package metadata and Railway deployment healthcheck configuration remain outstanding.
6. API 10 deterministic compatibility fingerprint/reuse algorithm is approved and documented; implementation and runtime tests remain outstanding.
7. Operational/security policy is approved as documented. Implementation and tests for ingress/WAF, CORS, request/query limits, timeout budgets, worker per-process concurrency, secrets provisioning/rotation, structured logging/redaction/retention and synthetic-only UI warnings remain outstanding.
8. **Deferred capacity decision:** verify Railway plan/resources and run synthetic load tests before selecting worker replica count or global queue saturation threshold. The suggested >100 queued threshold is not approved.
9. **Deferred telemetry-platform decision:** verify Railway log retention/availability and select the telemetry destination before configuring the approved 30-day ordinary-log retention target.
10. **Completed read-only SQL/contract cross-check (2026-12-07):** verified the exact nine tables and five callable `private.oauth_*` functions in Migration 003; the 11 API mappings against table/view/function availability; API/worker SELECT, INSERT, UPDATE and EXECUTE grants; public-read and worker lease-fenced RLS policies; the `oauth_investigation_run_review_state` view; Migration 004's `resume_requests` column grants, resume-only RLS policy and append-only trigger checks; Migration 005's two narrow generated-ID grants; and Migration 006's unchanged `oauth_respond_to_review` signature. No schema/function-count mismatch was found in the reviewed candidate migrations. This is a repository/CI-contract audit, not a live shared-Supabase inspection or runtime implementation test.

11. **API 7 pagination limitation:** its approved contract uses `limit`/`offset`; `offset` must be non-negative but has no separate upper bound. The 4 KiB aggregate query-string limit applies, and the approved database statement-timeout target remains relevant. No new offset maximum is authorized by this audit. Revisit only if dataset/latency testing demonstrates a need for an explicit bound.

These remaining items do not change the approved policy baseline. The read-only implementation-contract cross-check is complete for the current candidate migrations; Phase A.4.2 must not be marked frozen until each remaining implementation gate is either tested or explicitly deferred with safe constraints. Any future schema, grant, RLS, function-signature or transaction-boundary change requires this cross-check to be repeated.

## 17. Validation and implementation gate

Before Phase A.4.2 can be marked frozen:
- The approved API 1 URL/input/SSRF policy and API 4/5/11 and API 10 eligibility decisions are reflected consistently in the detailed contracts; API 5 serializer and all 32 redaction/leakage test groups in its detailed contract must be implemented and pass before API 5 is exposed; API 1 runtime security tests remain a pre-fetch implementation gate; API 11 version-source, response, exposure and readiness tests in its detailed contract must pass before deployment.
- Remaining security/operational defaults are either explicitly approved or intentionally deferred with documented safe implementation constraints.
- The 38-event persisted payload baseline is documented in `docs/event_payload_contract_matrix.md`. The user approved safe deferral of unrecovered semantic schemas on 2026-12-07: retain current Migration 003 checks, do not invent fields or tighten SQL validation, and define/test payloads against actual producer implementations before enabling those producer paths. This deferral does not claim all semantic payload schemas are complete.
- The stale API 1/API 10 documentation is reconciled.
- The master contract and linked detailed contracts agree.
- The API-to-database matrix has passed the read-only cross-check against current candidate SQL grants, RLS policies, review-state view, function signatures and transaction boundaries (recorded in §16.10). Repeat this audit if any related SQL contract changes.

Only after the above may Phase A.4.2 be marked **FROZEN** and Phase A.5 testing strategy begin. No FastAPI/worker implementation or shared Supabase change is authorized by this document.

## 18. Source documents

- `docs/api1_application_identity_contract.md`
- `docs/api2_3_investigation_read_contract.md`
- `docs/api6_8_guide_read_contract.md`
- `docs/api9_review_input_validation_contract.md`
- `docs/api10_explicit_resume_contract.md`
- `docs/api10_resume_compatibility_and_artifact_reuse.md`
- `docs/api10_compatibility_implementation_test_plan.md`
- `docs/error_registry_http_status_matrix.md`
- `docs/api11_health_version_exposure_contract.md`
- `docs/event_payload_contract_matrix.md`
- `docs/operational_security_policy_proposal.md`
- `db/migrations/003_oauth_assignment_phase1i6_1_3.sql`
- `db/migrations/004_oauth_assignment_api10_resume.sql`
- `db/migrations/005_oauth_assignment_api1_generated_ids.sql`
- `db/migrations/006_oauth_assignment_api9_review_validation.sql`
- PostgreSQL 17 GitHub Actions Run #45 (commit `408d3898f5e102c82c6ecd2a05135bd6f823a87b`): all workflow steps passed in the disposable CI database.
- PostgreSQL 17 GitHub Actions Run #46 (commit `9783e77d42f5f01ee60969f6ac2dd3e76c6d2e44`): workflow completed successfully after the Phase A.4.2 consolidation draft; this validates the documentation branch CI, not the newly approved behavioural contracts, which still require explicit implementation tests.
