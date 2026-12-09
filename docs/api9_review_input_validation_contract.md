> **Security amendment — API 9 (2026-12-09):** This document is subject to and MUST be read with [the Anonymous Capability Access Contract](anonymous_capability_access_contract.md). That contract supersedes any earlier statement here that describes this operation as public, unauthenticated, globally readable, or lacking user/workspace isolation. This operation requires the workspace management capability and must verify the path investigation and every nested review/run identifier against that workspace before any read or mutation. The security amendment changes authorization requirements only; preserve this document's request/response validation and domain-specific rules unless the capability contract explicitly states otherwise.

---

# API 9 — Review input and response contract

Status: approved Phase A.4.1 Blocker 3 contract. This is a contract and disposable-database implementation candidate; it does not change shared Supabase.

## Endpoint and action contract

`POST /api/v1/investigations/{investigation_id}/reviews/{review_id}/response`

Required header: `Idempotency-Key: <client-generated-key>`.

The request has exactly two top-level fields:

- `action`: `complete` or `dismiss`.
- `response`: completion object for `complete`; JSON `null` for `dismiss`.

Unknown top-level and nested fields are rejected (`extra="forbid"`). The caller cannot submit `resolution` or `decision`; these are server-derived values.

### Complete request

```json
{
  "action": "complete",
  "response": {
    "submitted_inputs": {
      "scope": "read"
    },
    "resolution_summary": "Selected read-only access."
  }
}
```

The Pydantic v2 request models are specified as follows (the application implementation will be added in Phase A.4.2):

```python
from typing import Literal
from pydantic import BaseModel, ConfigDict, StrictStr, field_validator, model_validator

class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

class ReviewCompletionInput(StrictModel):
    submitted_inputs: dict[StrictStr, StrictStr]
    resolution_summary: StrictStr

    @field_validator("resolution_summary")
    @classmethod
    def require_non_empty_summary(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("resolution_summary must not be empty")
        return value

class ReviewResponseRequest(StrictModel):
    action: Literal["complete", "dismiss"]
    response: ReviewCompletionInput | None

    @model_validator(mode="after")
    def enforce_action_response_pair(self):
        if self.action == "complete" and self.response is None:
            raise ValueError("complete requires a response object")
        if self.action == "dismiss" and self.response is not None:
            raise ValueError("dismiss requires response=null")
        return self
```

After model parsing, the API validates the submitted input keys and option values against the stored review definition. It must reject an unsupported stored input type rather than coercing it.

The completion object contains exactly:

- `submitted_inputs`: object mapping each supplied `input_key` to a string option `value`.
- `resolution_summary`: non-empty string after trimming whitespace.

The API validates the submitted object against the stored `required_input.inputs` before calling the database function.

### Dismiss request

```json
{
  "action": "dismiss",
  "response": null
}
```

Dismissal is not a completion answer. No client dismissal-reason field is accepted. The database records the existing fixed dismissal semantics (`user_cancelled`) and the existing `review.dismissed` event.

## Supported review input catalogue

Only `single_select` is supported in this implementation. The existing `review.required` event validator and `oauth_respond_to_review` database function both enforce this restriction.

For every stored input definition:

- `input_key` identifies the input.
- `input_type` must equal `single_select`.
- `required` controls whether the key must be present.
- `options` supplies allowed string `value` entries and display `label` entries.

Validation rules:

1. A completion requires at least one stored input definition. A review with an empty `inputs` array may be dismissed but cannot be completed.
2. Every required input key must be present.
3. An optional input key may be omitted.
4. Every submitted key must exist in the stored definitions; unknown keys are rejected.
5. Every submitted value must exactly match one of that input's stored option values.
6. Any stored input type other than `single_select` is unsupported and completion is rejected with HTTP 422. The API must not coerce it into a select.
7. Input definitions and options are server-owned review data. The client cannot replace their labels, values, required flags, or input types.
8. No new maximum string lengths, option counts, or input counts are introduced by this blocker. Existing global HTTP request-size protections remain applicable.

### Server-derived normalized response

FastAPI validates the public completion request and builds the internal JSON object passed to the existing PostgreSQL function. It contains exactly four keys: `resolution`, `decision`, `submitted_inputs`, and `resolution_summary`.

- If one or more options are submitted, `resolution` is `selected_option`.
- If all inputs are optional and none are submitted, `resolution` is `provided_information`.
- With exactly one input definition, `decision` is the selected string option value; if that optional input is omitted, `decision` is an empty JSON object.
- With multiple input definitions, `decision` is the complete `submitted_inputs` object.
- `submitted_inputs` and `resolution_summary` are carried through unchanged after validation.

The database function independently checks this normalized shape, confirms the resolution is explicitly present and supported, and verifies that the derived decision matches the submitted values. This closes the prior SQL NULL-comparison gap where a missing `resolution` could pass a `NOT IN` check.

## Idempotency and concurrency

- Same key + same canonical request hash: return the exact originally persisted API response.
- Same key + different canonical request hash: HTTP 409.
- A different key after the review has been resolved: HTTP 409.
- The first valid response wins. The database locks the owning run and then the stage row, preserving the existing global lock order (run → stage).
- Invalid requests do not change the review, write a response event, or consume the idempotency key.
- A review cannot be reopened.
- Idempotency remains in the existing `review_state.metadata.response_idempotency`; no table or column is added.

The canonical request hash is SHA-256 over UTF-8 JSON with sorted object keys, compact separators, and Unicode preserved. The hash input includes canonical lower-case UUID strings for the investigation and review IDs, the action, and the validated public response (or null for dismissal). It excludes the idempotency-key header itself and excludes server-derived `resolution` and `decision`. The API passes the lowercase 64-character hex digest to PostgreSQL.

## Success response — HTTP 200

The persisted success response has exactly eight top-level fields:

```json
{
  "investigation_id": "uuid",
  "review_id": "uuid",
  "review_state": "completed",
  "recorded_at": "timestamp",
  "event_id": "uuid",
  "sequence_number": 17,
  "investigation_status": "needs_review",
  "latest_run": {
    "run_id": "uuid",
    "run_number": 1,
    "status": "needs_review",
    "last_sequence_number": 17,
    "started_at": "timestamp",
    "completed_at": null
  }
}
```

For dismissal, `review_state` is `dismissed`. The `latest_run` object has exactly six fields: `run_id`, `run_number`, `status`, `last_sequence_number`, `started_at`, and `completed_at`.

- `investigation_status` is derived from the latest run's status.
- `latest_run.last_sequence_number` includes the newly recorded review event.
- `recorded_at` is the review event timestamp.
- The complete eight-field object is persisted with the idempotency record in the same PostgreSQL transaction as the review update and event insert. Replays return this stored snapshot; the API must not reconstruct it from later mutable state.

## Error handling

The public API retains the existing error envelope:

```json
{
  "error": {
    "code": "stable_error_code",
    "message": "Safe explanatory message",
    "details": null,
    "retryable": false,
    "request_id": "uuid"
  }
}
```

HTTP status mapping:

| Condition | HTTP status | Review mutation |
|---|---:|---|
| Malformed body, action/response mismatch, unsupported input type, missing required key, unknown key, invalid option value, invalid stored input shape | 422 | None |
| Same idempotency key with a different hash | 409 | None |
| Review already resolved by another request / different key after resolution | 409 | None |
| Review not found | 404 | None |
| Caller is not the API role | 403 | None |
| Unexpected internal failure | 500 | Transaction rolls back |

All 4xx responses are non-retryable without changing the request or state. The approved shared registry maps malformed/unsupported/invalid review input to `validation_error` (422), same-key/different-hash to `idempotency_conflict` (409), already-resolved review to `review_already_resolved` (409), missing review to `review_not_found` (404), wrong database caller role to `forbidden` (403), and unexpected failure to `internal_error` (500). **Preserve this API 9 mapping: do not add a new HTTP 503 mapping for API 9 in this decision.** Unexpected failures roll back the transaction. The full registry and endpoint matrix are in `docs/error_registry_http_status_matrix.md`.

## Existing database behavior retained

- Existing callable signature remains:
  `oauth_respond_to_review(investigation_id uuid, review_id uuid, action text, response jsonb, idempotency_key text, request_hash text)`.
- Existing event types remain `review.completed` and `review.dismissed`.
- Existing run/stage locking, first-valid-response behavior, review storage locations, review continuation marker, and idempotency storage remain in place.
- `resolution` and `decision` remain server-derived; only validated `submitted_inputs` and `resolution_summary` originate from the public completion request.
- No table, callable function, endpoint, event type, or investigation stage is added.

## Required validation

The PostgreSQL 17 disposable CI workflow must verify:

1. Migration 006 replaces the existing function without changing its signature or adding a callable runtime function.
2. Missing `resolution` is rejected (SQLSTATE 22023); this specifically tests the prior NULL-comparison defect.
3. An option value not present in `required_input` is rejected and the subsequent valid request can still resolve the review.
4. Successful completion returns exactly eight top-level fields and a six-field `latest_run` snapshot.
5. Same-key/same-hash replay returns the exact stored JSON response.
6. Same key with a different hash returns conflict.
7. Existing runtime smoke, worker lease fencing, and API 10 resume tests remain green.
8. Migration 006 rolls back cleanly before migrations 005, 004, and 003 are rolled back.
9. All tests use synthetic data in the disposable CI database; shared Supabase is not modified.

## Implementation boundary

- Migration 003 remains unchanged.
- Migration 006 is a candidate replacement of the existing function only.
- No FastAPI/worker application code exists yet. This document freezes the Pydantic request/validation contract for the later application implementation in Phase A.4.2.
- No shared Supabase migration is applied and no PR is merged by this work.
