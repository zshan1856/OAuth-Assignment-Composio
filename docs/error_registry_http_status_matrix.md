# Phase A.4.2 — Stable error-code registry and HTTP status matrix

Status: **approved by the user on 2026-12-07**, including rate limits and HTTP 429 `rate_limited`. API 10 success uses HTTP 202 Accepted. API 9 retains its existing unexpected-failure HTTP 500 mapping; no new API 9 HTTP 503 mapping is introduced.

This document standardizes public error identifiers and endpoint status handling. It does not add tables, columns, callable functions, endpoints, event types, stages, or event-envelope fields.

## 1. Shared public error envelope

All public API errors use exactly this envelope:

```json
{
  "error": {
    "code": "validation_error",
    "message": "The request is invalid.",
    "details": null,
    "retryable": false,
    "request_id": "UUID"
  }
}
```

Rules:
- `code` is one of the stable codes in §2.
- `message` is a safe, user-facing explanation; wording may be tailored to the specific occurrence without changing the code's meaning.
- `details` is `null` for this contract version. Do not introduce unapproved nested error details.
- `retryable` describes whether retrying the same operation without changing input or state can reasonably succeed.
- `request_id` is the API-generated correlation identifier for the request.
- Do not expose SQL error text, stack traces, provider secrets, raw browser traces, database internals, lease capabilities, private network addresses, DNS answers, internal URLs, or raw transport exceptions.
- Unexpected errors default to non-retryable `internal_error`. Known temporary service/dependency failures use `service_unavailable` only where the endpoint matrix permits it.
- Validation, not-found, forbidden, and conflict responses are non-retryable. The sole approved retryable 4xx response is HTTP 429 `rate_limited`.

## 2. Stable error-code registry

| Stable code | HTTP status | Retryable | Meaning and use |
|---|---:|---|---|\n| `unauthorized` | 401 | No | Missing, malformed, or invalid anonymous workspace/guide bearer capability. Does not reveal whether a resource exists. |
| `validation_error` | 422 | No | Invalid request body, path UUID, query parameter, required header, unsupported input, malformed URL, or API 1 URL/SSRF policy rejection. |
| `investigation_not_found` | 404 | No | The requested investigation does not exist. |
| `run_not_found` | 404 | No | The requested run does not exist. |
| `review_not_found` | 404 | No | The requested review does not exist. |
| `guide_not_found` | 404 | No | The investigation exists but has no published guide. |
| `guide_version_not_found` | 404 | No | The requested published guide version does not exist. |
| `idempotency_conflict` | 409 | No | An idempotency key is reused with a different canonical request hash. |
| `review_already_resolved` | 409 | No | The review has already been resolved/dismissed, or another distinct key attempts to resolve it again. |
| `run_not_resumable` | 409 | No | The requested run operation is incompatible with the latest run state or eligibility requirements. |
| `active_run_exists` | 409 | No | Another active run prevents the requested retry/resume operation. |
| `forbidden` | 403 | No | The caller lacks the required API database role for the operation. This is an internal API/database boundary response, not a browser credential mechanism. |
| `internal_error` | 500 | No by default | Unexpected internal failure. Return a sanitized message and roll back any uncommitted transaction. |
| `rate_limited` | 429 | Yes | The caller exceeded an approved ingress rate limit. Return a bounded integer `Retry-After` header from 1 to 3,600 seconds; the shared five-field error envelope remains unchanged. |
| `service_unavailable` | 503 | Yes | A known temporary API service or dependency failure prevents the operation; retrying later without changing input/state may succeed. |

### Code-selection rules

1. Same idempotency key + different canonical request hash always maps to `idempotency_conflict`.
2. API 9 review already resolved by a different key maps to `review_already_resolved`; same key + different hash remains `idempotency_conflict`.
3. API 10 eligibility/state rejection maps to `run_not_resumable`; a competing active run maps to `active_run_exists`. Same-key/different-hash remains `idempotency_conflict`.
4. API 1 invalid URL syntax, prohibited scheme, userinfo, IP literal, non-default port, DNS/address-policy rejection, or other request-time URL policy violation maps to `validation_error` with HTTP 422. Do not disclose DNS results, private addresses, or connection details.
5. API 1 remote retrieval timeout/failure after a valid request is represented by the existing source/investigation outcomes; it is not reclassified as a request validation error.
6. Missing investigation, run, review, guide, and guide version use their respective distinct 404 codes as listed above.
7. API 9 database function caller-role rejection maps to `forbidden` (403), as already specified by the API 9 contract.
8. Do not use `service_unavailable` to hide an unexpected programming/data-integrity failure. Those remain `internal_error` (500).
9. Ingress rate-limit rejection uses `rate_limited` (429), `retryable: true`, and an integer `Retry-After` header bounded to 1–3,600 seconds. The header is not an additional error-envelope field. Ingress must emit the exact shared five-field error envelope and a request ID; it must not return an undocumented provider/platform-specific body.

## 3. Endpoint-specific HTTP status matrix

APIs 1–10 additionally return HTTP 401 `unauthorized` when the required bearer capability is missing or invalid. API 11 remains public.\n\nThe following is the public HTTP contract for the 11 existing routes. It does not create new routes.

| API | Route | Success | 4xx responses | 5xx responses |
|---:|---|---:|---|---|
| 1 | `POST /api/v1/investigations` | 201 Created | 422 `validation_error`; 409 `idempotency_conflict`; 429 `rate_limited` | 500 `internal_error`; 503 `service_unavailable` |
| 2 | `GET /api/v1/investigations` | 200 OK | 422 `validation_error`; 429 `rate_limited` | 500 `internal_error`; 503 `service_unavailable` |
| 3 | `GET /api/v1/investigations/{investigation_id}` | 200 OK | 404 `investigation_not_found`; 422 `validation_error`; 429 `rate_limited` | 500 `internal_error`; 503 `service_unavailable` |
| 4 | `GET /api/v1/investigations/{investigation_id}/runs/latest` | 200 OK | 404 `investigation_not_found`; 422 `validation_error`; 429 `rate_limited` | 500 `internal_error`; 503 `service_unavailable` |
| 5 | `GET /api/v1/runs/{run_id}/events` | 200 OK | 404 `run_not_found`; 422 `validation_error`; 429 `rate_limited` | 500 `internal_error`; 503 `service_unavailable` |
| 6 | `GET /api/v1/investigations/{investigation_id}/guide` | 200 OK | 404 `investigation_not_found` or `guide_not_found`; 422 only for malformed path UUID; 429 `rate_limited` | 500 `internal_error`; 503 `service_unavailable` |
| 7 | `GET /api/v1/investigations/{investigation_id}/guide-versions` | 200 OK | 404 `investigation_not_found`; 422 `validation_error`; 429 `rate_limited` | 500 `internal_error`; 503 `service_unavailable` |
| 8 | `GET /api/v1/guide-versions/{guide_version_id}` | 200 OK | 404 `guide_version_not_found`; 422 `validation_error` for malformed UUID; 429 `rate_limited` | 500 `internal_error`; 503 `service_unavailable` |
| 9 | `POST /api/v1/investigations/{investigation_id}/reviews/{review_id}/response` | 200 OK | 422 `validation_error`; 409 `idempotency_conflict` or `review_already_resolved`; 404 `review_not_found`; 403 `forbidden`; 429 `rate_limited` | 500 `internal_error` only for unexpected failure under the existing API 9 mapping |
| 10 | `POST /api/v1/investigations/{investigation_id}/runs` | **202 Accepted** | 422 `validation_error`; 409 `idempotency_conflict`, `run_not_resumable`, or `active_run_exists`; 404 `investigation_not_found`; 429 `rate_limited` | 500 `internal_error`; 503 `service_unavailable` |
| 11 | `GET /api/v1/health` | 200 OK when healthy | 422 `validation_error` for any query parameter or request body; 429 `rate_limited` | 503 `service_unavailable` when readiness fails |

### Endpoint clarifications

- **API 1:** Successful creation remains HTTP 201. Invalid input and URL-policy rejections are HTTP 422. Same-key/different-hash replay conflict is HTTP 409. The original creation response snapshot/idempotency semantics are unchanged.
- **API 2:** An empty result is HTTP 200 with an empty `items` array; it is not a 404.
- **API 3:** A syntactically valid UUID that does not identify an investigation is 404. A malformed UUID is 422.
- **API 4:** If the investigation exists but has no run, return HTTP 200 with `latest_run: null` and `stage_progress: []`. Only a missing investigation is 404.
- **API 5:** Invalid `after_sequence`, `limit`, unknown query parameters, or malformed run UUID are 422. A valid but unknown run UUID is 404.
- **API 6:** Check investigation existence first. An existing investigation without a published version is 404 `guide_not_found`; a missing investigation is 404 `investigation_not_found`.
- **API 7:** An existing investigation with no published versions returns HTTP 200 with an empty `versions` array. Invalid pagination/query is 422.
- **API 8:** A malformed guide-version UUID is 422; a valid UUID with no matching published version is 404.
- **API 9:** Preserve its approved exact mapping: malformed/unsupported/invalid stored review input 422; idempotency conflict or already-resolved review 409; missing review 404; wrong database caller role 403; unexpected failure 500 with transaction rollback. **Do not add a new API 9 503 mapping in this decision.** The database function signature, atomicity and exact eight-field success response remain unchanged.
- **API 10:** Both accepted resume and retry requests return HTTP 202 Accepted because execution is queued for asynchronous worker processing. The six-field success response and run/idempotency semantics remain unchanged. Eligibility and the deterministic compatibility/artifact-reuse algorithm are separately approved in the API 10 contracts; their implementation and runtime tests remain outstanding.
- **API 11:** The endpoint is a parameterless `GET /api/v1/health`. Any query string or request body is rejected with the shared HTTP 422 `validation_error` envelope before the database readiness probe. A valid request returns the exact four-field healthy response only when the bounded database probe succeeds; missing database configuration, connectivity failure, or an unexpected database login role returns HTTP 503 `service_unavailable`. HTTP 429 `rate_limited` is an ingress/WAF responsibility and must use the shared error envelope plus a bounded `Retry-After` header. Health does not imply worker health.

## 4. Retryability and transaction behaviour

- A 4xx response is not retryable without changing request input or application state, except `rate_limited` (429).
- `rate_limited` (429) is retryable after the interval indicated by the bounded `Retry-After` header.
- `service_unavailable` (503) is retryable.
- `internal_error` (500) is non-retryable by default. A later, explicit error classification may identify a known transient failure, but must not expose raw dependency exceptions.
- API 1, API 9 and API 10 preserve their existing atomic transaction boundaries. Failed operations must not leave partial investigation/run/review/event/idempotency writes.
- For API 9 specifically, unexpected failures continue to return 500 and roll back. No 503 classification is added by this approved registry/matrix.
- API 10's 202 means accepted/queued, not completed. Clients read run state through the existing API 4 and event history through API 5.

## 5. Architecture and implementation boundary

- No table, column, callable database function, endpoint, event type, stage, or persisted event-envelope field is added.
- No database migration is required for this documentation-only contract.
- FastAPI owns mapping internal exceptions/validation outcomes to this public registry. API 11 request-shape validation is enforced at the ASGI boundary without draining an unbounded request body. API 11 ingress rate limiting remains an infrastructure responsibility; this application does not claim to implement it.
- Database SQLSTATEs are implementation inputs, not public API error codes. Never expose raw SQLSTATE, SQL message, constraint names, or database detail fields directly.
- Worker/source retrieval outcomes remain durable investigation state/events; they are not automatically public HTTP errors after API 1 has accepted the work.
- This contract does not claim FastAPI/worker implementation or runtime tests already exist.
