> **Security amendment — API 5 (2026-12-09):** This document is subject to and MUST be read with [the Anonymous Capability Access Contract](anonymous_capability_access_contract.md). That contract supersedes any earlier statement here that describes this operation as public, unauthenticated, globally readable, or lacking user/workspace isolation. API 5 requires the workspace management capability and must resolve the run through its parent investigation before returning the existing redacted projection. The security amendment changes authorization requirements only; preserve this document's request/response validation and domain-specific rules unless the capability contract explicitly states otherwise.

---

# API 5 — Run event history and public redaction contract

Status: **User-approved public projection/redaction policy (2026-12-07).** This is a read-only API contract. It does not add a table, column, callable database function, endpoint, event type, investigation stage, or persisted event-envelope field. It defines a safe public projection of the existing 14-field stored event envelope; it does not claim that the FastAPI route has been implemented.

## 1. Route and pagination

`GET /api/v1/runs/{run_id}/events`

Query parameters:

| Parameter | Type | Default | Contract |
|---|---|---:|---|
| `after_sequence` | integer | 0 | Minimum 0. Return only events with persisted `sequence_number > after_sequence`. |
| `limit` | integer | 100 | Range 1–500. |
 
Reject unknown query parameters. Reject malformed UUIDs, negative/non-integer sequence values, and limits outside 1–500 with HTTP 422 `validation_error`. Return HTTP 404 `run_not_found` when the valid run UUID does not exist. Use the shared five-field error envelope and stable registry.

The persisted event payload acceptance baseline is separately inventoried in `docs/event_payload_contract_matrix.md`. That document records Migration 003's required keys and SQL checks; this API 5 document defines only the public response projection. Never treat the public allowlist as the internal producer schema.\n\nEvents are ordered by persisted `sequence_number ASC`. Pagination is sequence-based; the next request passes the last returned sequence as `after_sequence`. Response shape:

```json
{
  "run_id": "UUID",
  "events": [],
  "pagination": {
    "after_sequence": 0,
    "limit": 100,
    "last_sequence_number": 0,
    "has_more": false
  }
}
```

The event array contains public projections, not stored rows. `last_sequence_number` is the final returned event's sequence number; when no event is returned, it echoes the requested `after_sequence`. `has_more` is true only when at least one additional event after the returned page exists. The implementation may fetch `limit + 1` rows to determine this flag but must not return the extra row.

## 2. Non-negotiable projection invariants

1. Preserve exactly the existing 14 top-level envelope field names and their order-independent JSON meaning:
   `event_id`, `event_version`, `event_type`, `event_timestamp`, `run_id`, `trace_id`, `stage_run_id`, `parent_event_id`, `sequence_number`, `producer`, `payload`, `artifact_refs`, `error`, `metadata`.
2. Preserve the existing 38 event types. Do not add or rename event types.
3. Construct every public event using an explicit response model and allowlist. Never return the stored event JSON, `SELECT e.*`, raw payload, raw metadata, raw error, or raw artifact references.
4. Unknown fields are dropped recursively. Unknown event types fail closed and are not published as a raw event.
5. Do not expose database-only `idempotency_key`, `request_hash`, or any idempotency replay data.
6. Never expose worker identity, lease expiry/generation/capability/digest, SQL details, stack traces, provider responses/secrets, private network addresses, DNS answers, internal URLs, raw transport exceptions, browser traces, console output, screenshots, downloads, or storage URLs.
7. This projection is public prototype/history data, not user-private data. Do not imply per-user ownership or confidentiality.
8. Redaction occurs server-side in FastAPI before serialization. WeWeb receives only the public projection. Supabase Broadcast remains a refresh signal, not an alternate event-history transport.

## 3. Exact public envelope projection

Every event object returned by API 5 has exactly these 14 properties:

| Field | Public rule |
|---|---|
| `event_id` | Preserve UUID. |
| `event_version` | Preserve only a non-empty bounded version string; otherwise fail closed for that event. |
| `event_type` | Preserve only one of the 38 frozen event types. |
| `event_timestamp` | Preserve normalized ISO-8601 timestamp. |
| `run_id` | Preserve UUID. |
| `trace_id` | Preserve UUID. |
| `stage_run_id` | Preserve UUID or JSON null. |
| `parent_event_id` | Preserve UUID or JSON null. |
| `sequence_number` | Preserve positive persisted integer. |
| `producer` | Return the controlled public producer mapping in §4; never pass stored producer strings through. |
| `payload` | Return only the event-specific allowlisted fields in §5; unknown or unapproved fields are removed. |
| `artifact_refs` | Always return an empty array `[]` in this contract version. |
| `error` | Return null or the safe public error object in §6. |
| `metadata` | Always return an empty object `{}`. |

All 14 keys are present. Nullable fields remain explicit JSON null. Do not add a `redacted` flag or any other envelope property.

### Database access constraint

Migration 003 currently grants `oauth_api` SELECT access to the events table, including the internal idempotency column. The FastAPI repository must explicitly select only the required persisted columns and must never use `SELECT *`. It must not select or serialize the top-level `idempotency_key` column. The existing grants/RLS are not changed by this contract.

## 4. Producer projection

Stored producer objects contain exactly `producer_type`, `producer_name`, and `producer_version`. The public producer object retains that exact three-key shape but is generated from the approved `producer_type` enum only:

| Stored `producer_type` | Public `producer_type` | Public `producer_name` |
|---|---|---|
| `orchestrator` | `orchestrator` | `orchestrator` |
| `ai_agent` | `ai_agent` | `ai_agent` |
| `deterministic_service` | `deterministic_service` | `deterministic_service` |
| `browser_automation` | `browser_automation` | `browser_automation` |

Public `producer_version` is the fixed literal `public-v1`. Do not expose arbitrary internal producer names or versions. An unknown producer type fails closed; do not fall back to the stored values.

## 5. Event-specific public payload allowlists

All event payloads are newly constructed JSON objects. The following table is exhaustive for this contract version. Any field not listed for an event is dropped, even if present in the stored payload. Values must also pass the type/enum/bounds rules below. When an allowlisted value is absent or invalid, omit that property; never substitute raw source data.

| Event type | Public payload keys |
|---|---|
| `investigation.created` | `{}` |
| `investigation.started` | `execution_mode` |
| `investigation.needs_review` | `{}` |
| `investigation.completed` | `{}` |
| `investigation.partial` | `{}` |
| `investigation.failed` | `{}` |
| `investigation.cancelled` | `{}` |
| `stage.started` | `stage_name`, `attempt_number`, `execution_reason` |
| `stage.completed` | `stage_name`, `attempt_number`, `stage_status`, `duration_ms` |
| `stage.needs_review` | `stage_name`, `attempt_number`, `stage_status` |
| `stage.blocked` | `stage_name`, `attempt_number`, `stage_status` |
| `stage.failed` | `stage_name`, `attempt_number`, `stage_status`, `retry_eligible` |
| `stage.skipped` | `stage_name`, `stage_status` |
| `component.started` | `component_type`, `attempt_number`, `execution_reason` |
| `component.completed` | `component_type`, `attempt_number`, `execution_status`, `duration_ms` |
| `component.failed` | `component_type`, `attempt_number`, `execution_status`, `duration_ms`, `retry_eligible` |
| `source.discovered` | `authority` |
| `source.retrieved` | `retrieval_status`, `http_status`, `content_type` |
| `source.partially_retrieved` | `{}` |
| `source.inaccessible` | `{}` |
| `source.failed` | `{}` |
| `evidence.claim_created` | `evidence_level`, `confidence` |
| `evidence.claim_updated` | `verification` |
| `evidence.claim_conflict_detected` | `{}` |
| `test.started` | `{}` |
| `test.completed` | `execution_status`, `duration_ms` |
| `test.failed` | `{}` |
| `test.skipped` | `{}` |
| `artifact.created` | `{}` |
| `artifact.validated` | `{}` |
| `artifact.rejected` | `{}` |
| `review.required` | `review_type` |
| `review.completed` | `review_type` |
| `review.dismissed` | `{}` |
| `investigation.warning` | `{}` |
| `investigation.error` | `{}` |
| `execution.retry_scheduled` | `retry_target_type`, `attempt_number`, `next_attempt_number`, `delay_seconds`, `maximum_attempts` |
| `execution.retry_started` | `retry_target_type`, `attempt_number` |

### Payload value validation

- `stage_name`: one of the nine frozen stage names.
- `stage_status`: one of the existing stored stage statuses (`completed`, `needs_review`, `blocked`, `failed`, `skipped`). A null or missing stage status is omitted; do not synthesize `running`.
- `execution_mode`: `initial`, `resume`, or `retry`.
- `execution_reason`: `initial`, `retry`, `resume`, or `manual_rerun`.
- `attempt_number`, `next_attempt_number`, `maximum_attempts`: positive integers; `next_attempt_number` must be greater than `attempt_number`; `maximum_attempts` must be at least `next_attempt_number`.
- `duration_ms`: integer from 0 through 86,400,000 (24 hours).
- `retry_eligible`: JSON boolean.
- `component_type`: `ai_agent` or `deterministic_service`.
- `execution_status`: for component events, `completed` on `component.completed` and `failed` on `component.failed`; for `test.completed`, exactly `completed`.
- `authority`: `official`, `third_party`, `community`, or `unknown`.
- `retrieval_status`: `retrieved` only for `source.retrieved`.
- `http_status`: integer 100–599, otherwise omitted.
- `content_type`: lowercase MIME type token only (type/subtype); omit parameters, URLs, filenames and unrecognized free text.
- `evidence_level`: `confirmed_through_testing`, `official_documentation`, `inferred`, or `unknown`.
- `confidence`: `high`, `medium`, or `low`.
- `verification`: `verified`, `not_verified`, `partially_verified`, `conflicting`, or `not_applicable`.
- `review_type`: `application_identity`, `scenario_clarification`, `evidence_conflict`, `missing_information`, `browser_intervention`, `safety_confirmation`, or `other`.
- `retry_target_type`: `component` or `stage`; do not expose component/stage IDs, names, or nested retry target objects.
- `delay_seconds`: integer from 0 through 86,400.
- `retry_after_seconds` in errors (§6): integer from 0 through 86,400, otherwise null.

No arbitrary free-text field is public in this contract version. This includes `source_key`, source URL/title/excerpt, `claim_key`, `claim_text`, claim IDs/references, `test_name`, test IDs, artifact IDs/types, review ID/title/description/prompt/requested action/required inputs/decision/submitted inputs/resolution summary, failure/skip/block/retry reasons, and all unlisted fields.

The `source.retrieved` content type is not an arbitrary source descriptor: only a syntactically valid MIME type is retained. The public projection never includes the source URL, query string, redirect target or retrieved content.

## 6. Safe public error projection

Stored event errors have a wider internal structure. API 5 must never return the stored error object directly. For a non-null stored error, construct exactly:

```json
{
  "error_id": "UUID",
  "error_category": "source_retrieval_error",
  "message": "A source retrieval operation failed.",
  "retryable": true,
  "retry_after_seconds": null
}
```

Rules:

- `error_id`: preserve only a valid UUID; otherwise return JSON null so the public error object always has exactly five keys.
- `error_category`: preserve only one of the existing stored error categories: `input_validation_error`, `application_resolution_error`, `source_discovery_error`, `source_retrieval_error`, `managed_auth_lookup_error`, `evidence_extraction_error`, `agent_execution_error`, `browser_execution_error`, `rate_limit_error`, `provider_unavailable`, `schema_validation_error`, `database_error`, `internal_error`. Unknown category fails closed to the generic `internal_error` category.
- `message`: generate from a fixed server-side category-to-message map; never copy the stored `message`.
- `retryable`: preserve only a JSON boolean; otherwise false.
- `retry_after_seconds`: preserve only an integer in the range 0–86,400; otherwise JSON null.
- Never include stored `error_code`, `http_status`, `failed_component`, or `details`.

Fixed public messages:

| Category | Public message |
|---|---|
| `input_validation_error` | The investigation input could not be validated. |
| `application_resolution_error` | The application identity could not be resolved. |
| `source_discovery_error` | A source discovery operation failed. |
| `source_retrieval_error` | A source retrieval operation failed. |
| `managed_auth_lookup_error` | The managed OAuth lookup could not be completed. |
| `evidence_extraction_error` | Evidence could not be extracted. |
| `agent_execution_error` | An analysis operation could not be completed. |
| `browser_execution_error` | A browser test could not be completed. |
| `rate_limit_error` | A dependency rate limit prevented this operation. |
| `provider_unavailable` | A required provider is temporarily unavailable. |
| `schema_validation_error` | An internal result did not pass validation. |
| `database_error` | A data operation could not be completed. |
| `internal_error` | An internal operation could not be completed. |

If the stored error is null, public `error` is JSON null. If the stored error is malformed or lacks a valid category, use the generic safe `internal_error` projection; never leak the malformed object.

## 7. Artifact references and metadata

- Public `artifact_refs` is always `[]`. Artifact identifiers and types are not sufficient authorization to retrieve artifact content, and the current contract does not define a public artifact download/access route.
- Public `metadata` is always `{}`. Stored metadata includes idempotency keys and request hashes and may contain other implementation-specific fields. No metadata key is approved for public event history at this time.
- These are response projection decisions only. Do not remove, rename or change stored metadata/artifact references.

## 8. API 3 and guide API boundaries

- API 3 remains a detail summary: latest run, stage progress, pending reviews and guide pointer. It does not include event history.
- API 5 is the only event-history route and returns the redacted projection defined here.
- API 6–8 remain the guide read routes. API 8 returns the exact immutable published guide JSON as stored; API 5 does not embed guide JSON or duplicate guide content.
- A public event is not evidence that a source claim or test is verified. Consumers must use the guide/evidence sections for the authoritative evidence state.

## 9. Required API 5 projection/redaction tests

These are mandatory implementation tests before API 5 is exposed. Use synthetic fixtures only. They must exercise the FastAPI serializer and repository projection, not merely assert that the SQL table accepts an event.

### Envelope and pagination

1. Assert each returned event has exactly the 14 approved keys; no missing or additional keys.
2. Assert the public event retains original event IDs, event version/type/timestamp, run/trace/stage/parent IDs and persisted sequence.
3. Assert all 38 allowed event types are recognized; unknown type fails closed and never returns raw content.
4. Assert ascending sequence order and strict `sequence_number > after_sequence`.
5. Assert default `after_sequence=0`, default `limit=100`, min/max limits 1/500, and rejection of unknown query parameters.
6. Assert `limit+1` detection sets `has_more` correctly without returning the extra row; empty-page last sequence echoes `after_sequence`.
7. Assert malformed run UUID and invalid query values return 422; valid missing run returns 404 with the registered error envelope.

### Producer and metadata/artifact suppression

8. Assert each of the four approved producer types maps to the controlled public name and fixed `public-v1` version.
9. Assert arbitrary stored producer name/version never appears in response.
10. Assert public metadata is exactly `{}`, even when stored metadata includes idempotency key, request hash, lease capability digest, arbitrary nested keys or secrets.
11. Assert public artifact_refs is exactly `[]`, even when stored refs include IDs, types, URLs, filenames or nested metadata.
12. Assert repository query explicitly selects permitted columns and never selects the table's top-level `idempotency_key` column.

### Payload allowlist and redaction

13. Parameterize tests across all 38 event types; verify only the exact allowlist in §5 can appear.
14. Inject unknown top-level and nested payload keys; assert they are dropped recursively.
15. Inject source URLs with userinfo, query strings, fragments, private IPs, redirects, filenames and excerpts; assert none appear in source event responses.
16. Inject evidence claim text, keys, identifiers, source refs and contradiction details; assert none appear.
17. Inject test names/IDs, assertion text, browser metadata, console logs, screenshots, downloads and raw execution results; assert none appear.
18. Inject review prompts, descriptions, titles, requested actions, required inputs, submitted answers, decisions and resolution summaries; assert none appear.
19. Inject stack traces, exception messages, raw provider responses, API keys, cookies, authorization headers, SQL text, connection strings, internal hostnames and IP addresses in every payload family; assert none appear.
20. Assert enum, scalar type, MIME syntax and numeric-boundary validation for every allowlisted field. Invalid values are omitted, never passed through.
21. Assert empty public payload `{}` for the event types explicitly marked empty in §5, regardless of stored payload contents.

### Error projection

22. Parameterize all 13 known stored error categories and assert the exact fixed public message mapping.
23. Assert only `error_id`, `error_category`, `message`, `retryable`, `retry_after_seconds` appear.
24. Assert stored error_code, http_status, failed_component, details, arbitrary nested secrets and raw message never appear.
25. Assert malformed/missing category becomes the generic internal_error projection; null stored error remains null.
26. Assert retry_after_seconds boundaries 0 and 86400 are accepted; negative, fractional, string, null-invalid and >86400 values become null.

### Cross-contract and leakage regression

27. Assert API 3 response still has no full event history.
28. Assert API 5 never returns full guide JSON or guide source excerpts.
29. Assert error responses use the exact shared five-field public error envelope and approved API 5 status mapping.
30. Capture serialized response fixtures and scan for sentinel secrets/strings placed in every prohibited storage field; none may occur anywhere in the response.
31. Assert logs and exception telemetry do not include raw event payload, metadata, error details, idempotency values, source URLs/query strings or secrets.
32. Assert WeWeb-facing Broadcast messages contain no event payload/artifact/error data; Broadcast remains notification-only.

## 10. Implementation and security boundary

- FastAPI owns the public projection and response validation. A dedicated serializer/model should be the only path from stored event rows to API 5 JSON.
- Repository SQL uses bound parameters and explicit columns. Do not use `SELECT e.*`.
- Do not change Migration 003 grants or RLS as part of this documentation contract. The current API database role's table-level SELECT includes internal columns; the implementation must not select them.
- No new database view/function/table/column is authorized by this contract. If implementation later demonstrates that the current grants cannot safely support explicit-column access, stop and request approval before proposing a privilege or schema change.
- Do not broadcast raw events or public event payloads through Supabase Broadcast.
- No event content is safe merely because it was persisted successfully. Persistence validation and public disclosure are separate boundaries.
- This contract does not claim FastAPI code, serializer, route, or runtime redaction tests exist yet.

## 11. Frozen scope and explicit non-goals

No change to:
- 9 database tables;
- 5 callable `private.oauth_*` functions;
- 11 public API operations;
- 9 investigation stages;
- 38 event types;
- exact 14-field persisted event envelope;
- PostgreSQL-backed durable queue;
- event append/idempotency/sequence semantics;
- guide JSONB schema or immutable guide publication;
- existing RLS/grants/migrations.

This contract authorizes only the public API 5 response projection described above. Implementation and tests remain future work and must pass §9 before API 5 is exposed.
