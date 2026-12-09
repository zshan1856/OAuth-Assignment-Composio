> **Security amendment — APIs 2–3 (2026-12-09):** This document is subject to and MUST be read with [the Anonymous Capability Access Contract](anonymous_capability_access_contract.md). That contract supersedes any earlier statement here that describes this operation as public, unauthenticated, globally readable, or lacking user/workspace isolation. API 2 lists only investigations in the presented workspace; API 3 requires the workspace management capability. The prior global/public-list semantics are superseded. The security amendment changes authorization requirements only; preserve this document's request/response validation and domain-specific rules unless the capability contract explicitly states otherwise.

---

# APIs 2–3 — Investigation read contracts

Status: approved Phase A.4.1 Blocker 5 contract. These are read-only API contracts. No table, column, callable function, endpoint, event type, or investigation stage is added. This document freezes public response shapes and read-model derivation; it does not claim FastAPI implementation exists.

## Shared read-model rules

- Both endpoints read the current canonical application link from `oauth_investigations.application_id`. API 1's original creation response is an immutable snapshot and is not reused as a later read response.
- If application resolution has not completed, `application_id` and `application` are explicitly JSON `null`.
- The latest run is the row with the greatest `run_number` for the investigation. `investigation_status` is derived from that run's `status`; it is not a stored investigation column.
- If no run exists (a defensive legacy/inconsistent-data case), `latest_run` and `investigation_status` are both `null`. Normal API 1 creation creates the initial run atomically.
- API 2 and API 3 never expose worker identity, lease timestamps, lease generation, capability digests, idempotency hashes, raw internal error JSON, or unfiltered event history.
- The current prototype's Migration 003 RLS policies intentionally grant public read access to `oauth_api`. These endpoints do not claim user-specific ownership isolation. Do not describe the returned list/detail as private user-owned data.
- All read queries use bound parameters. No endpoint performs writes.

## API 2 — List investigations

`GET /api/v1/investigations`

### Query parameters

| Parameter | Type | Default | Contract |
|---|---|---|---|
| `status` | string | omitted | Optional exact latest-run status filter. Allowed: `queued`, `running`, `needs_review`, `completed`, `partial`, `failed`, `cancelled`. |
| `q` | string | omitted | Optional trimmed, case-insensitive literal substring search across `submitted_input`, application `canonical_name`, and `canonical_domain`. Treat `%` and `_` as literal characters, not SQL wildcards. |
| `limit` | integer | omitted | Omitted means return all matching rows (preserves the unbounded original list behavior). If supplied, must be 1–100. |
| `cursor` | string | omitted | Opaque URL-safe cursor. Allowed only when `limit` is supplied. Cursor is bound to the sort tuple `(created_at, investigation_id)`; clients must not parse or construct it. |

Unknown query parameters are rejected. Empty/whitespace-only `q` is treated as omitted. A cursor without a limit is HTTP 422. Invalid status, limit, or cursor is HTTP 422.

### Ordering and pagination

- Sort by `created_at DESC, investigation_id DESC` (UUID tie-breaker).
- Without `limit`, return all matching rows; `pagination.limit` and `next_cursor` are null and `has_more` is false.
- With `limit`, use keyset pagination, not offset pagination. The cursor represents the last returned row's `created_at` and `investigation_id`; the next page selects rows strictly after that tuple in descending order.
- Return `next_cursor` only when an additional matching row exists. Otherwise it is null.
- The cursor is opaque and integrity-protected by the API implementation. It is not an authorization token.
- `has_more` is true exactly when `next_cursor` is non-null.

### HTTP 200 response — exact shape

```json
{
  "items": [
    {
      "investigation_id": "UUID",
      "application_id": "UUID or null",
      "application": {
        "canonical_name": "Slack",
        "canonical_domain": "slack.com",
        "website_url": "https://slack.com"
      },
      "investigation_status": "completed",
      "created_at": "ISO-8601 timestamp",
      "latest_run": {
        "run_id": "UUID",
        "run_number": 1,
        "status": "completed"
      },
      "published_guide": {
        "guide_version_id": "UUID",
        "version_number": 1,
        "published_at": "ISO-8601 timestamp"
      }
    }
  ],
  "pagination": {
    "limit": null,
    "next_cursor": null,
    "has_more": false
  }
}
```

Exact item keys: `investigation_id`, `application_id`, `application`, `investigation_status`, `created_at`, `latest_run`, `published_guide`.

- `application` is null when `application_id` is null; otherwise it has exactly `canonical_name`, `canonical_domain`, `website_url`. Optional database values remain JSON null; keys are not omitted.
- `latest_run` is null only for a legacy/inconsistent investigation without a run; otherwise it has exactly `run_id`, `run_number`, `status`.
- `published_guide` is null when no guide version exists; otherwise it has exactly `guide_version_id`, `version_number`, `published_at` for the greatest `version_number`.
- No full `guide_json`, scenario input, stage details, or review details appear in the list response.
- Empty result: `{"items":[],"pagination":{"limit":null,"next_cursor":null,"has_more":false}}` when no limit was supplied; with a supplied limit, the pagination object echoes that limit.

### Errors

- 422 `validation_error`: unknown query parameter, invalid status, invalid limit, cursor without limit, malformed/tampered cursor.
- Unexpected internal failures use the existing error envelope; do not expose SQL details.

## API 3 — Investigation detail

`GET /api/v1/investigations/{investigation_id}`

### HTTP 200 response — exact shape

```json
{
  "investigation_id": "UUID",
  "application_id": "UUID or null",
  "submitted_input": "Slack",
  "submitted_url": null,
  "scenario_input": {},
  "created_at": "ISO-8601 timestamp",
  "updated_at": "ISO-8601 timestamp",
  "application": {
    "canonical_name": "Slack",
    "normalized_name": "slack",
    "canonical_domain": "slack.com",
    "website_url": "https://slack.com",
    "developer_url": "https://api.slack.com",
    "composio_toolkit_slug": "slack"
  },
  "investigation_status": "needs_review",
  "latest_run": {
    "run_id": "UUID",
    "run_number": 1,
    "execution_mode": "initial",
    "status": "needs_review",
    "started_at": "ISO-8601 timestamp or null",
    "completed_at": null,
    "last_event_sequence": 12,
    "current_stage": "application_resolution or null"
  },
  "stage_progress": [
    {
      "stage_name": "application_resolution",
      "attempt_number": 1,
      "status": "needs_review or null or another stored stage status",
      "started_at": "ISO-8601 timestamp or null",
      "completed_at": "ISO-8601 timestamp or null"
    }
  ],
  "pending_reviews": [
    {
      "review_id": "UUID",
      "review_type": "scenario_clarification",
      "reason_code": "missing_information",
      "title": "Clarify access requirements",
      "description": "Select the required access scope.",
      "requested_action": "Select one option",
      "required_inputs": [],
      "blocking_scope": "investigation",
      "can_continue_without_resolution": false,
      "created_at": "ISO-8601 timestamp"
    }
  ],
  "published_guide": {
    "guide_version_id": "UUID",
    "version_number": 1,
    "published_at": "ISO-8601 timestamp"
  }
}
```

Exact top-level keys: `investigation_id`, `application_id`, `submitted_input`, `submitted_url`, `scenario_input`, `created_at`, `updated_at`, `application`, `investigation_status`, `latest_run`, `stage_progress`, `pending_reviews`, `published_guide`.

- `application` is null until resolved; otherwise it has exactly `canonical_name`, `normalized_name`, `canonical_domain`, `website_url`, `developer_url`, `composio_toolkit_slug`. Preserve null optional values.
- `latest_run` is null if there is no run. Otherwise its exact keys are `run_id`, `run_number`, `execution_mode`, `status`, `started_at`, `completed_at`, `last_event_sequence`, `current_stage`.
- `current_stage` is the stage name of the earliest pipeline stage whose latest attempt has `started_at IS NOT NULL` and `status IS NULL`. If there is no currently running stage attempt, it is null. Do not infer it from a review or from a stage that has already reached a terminal status.
- `stage_progress` is for the latest run only. Include at most one row per stage: its greatest `attempt_number`. Sort in the frozen pipeline order: `application_resolution`, `documentation_discovery`, `managed_oauth_lookup`, `evidence_extraction`, `test_planning`, `browser_execution`, `guide_composition`, `guide_validation`, `guide_publication`. A stage with no attempt is omitted. Preserve a null status for a started, non-terminal attempt; do not synthesize a new status.
- Each stage progress item has exactly `stage_name`, `attempt_number`, `status`, `started_at`, `completed_at`.
- `pending_reviews` combines unresolved reviews from the latest run's investigation-level `metadata.review_state.reviews` and all latest-run stage-run `review_state.reviews`. Include only entries whose stored `status` is exactly `pending`. Sort by `created_at ASC, review_id ASC`. The review source is represented by the existing storage location; no new source field is added.
- Map the stored review fields as follows: `prompt` → public `description`; `context.reason_code`, `context.requested_action`, `context.blocking_scope`, and `context.can_continue_without_resolution` → same-named public fields; `required_input.inputs` → `required_inputs`. `title`, `review_type`, `review_id`, and `created_at` pass through. Do not return internal review metadata, idempotency data, or a completed/dismissed review's response.
- `published_guide` points to the greatest published `version_number` and has exactly `guide_version_id`, `version_number`, `published_at`; null when no published guide exists.
- Do not embed the full guide. API 6 and API 8 remain the guide read endpoints.

### Errors

- 404 `investigation_not_found`: no investigation exists for the supplied UUID.
- 422 `validation_error`: path value is not a valid UUID.
- Unexpected internal failures use the existing error envelope and do not expose SQL details.

## Shared error envelope

```json
{
  "error": {
    "code": "investigation_not_found",
    "message": "Investigation not found.",
    "details": null,
    "retryable": false,
    "request_id": "UUID"
  }
}
```

The existing error-code registry remains authoritative for literal codes. No new global error catalogue is introduced.

## Existing database sources

| Response data | Existing source |
|---|---|
| `investigation_id`, `submitted_input`, `submitted_url`, `scenario_input`, `created_at`, `updated_at` | `oauth_investigations` |
| Current `application_id` | `oauth_investigations.application_id` |
| Application names/domains/URLs/Composio slug | `oauth_applications` |
| Latest run identity, mode, status, timestamps, sequence | Greatest `run_number` in `oauth_investigation_runs` |
| `investigation_status` | Derived from latest run status |
| Stage progress/current stage | Latest-run `oauth_investigation_stage_runs` |
| Investigation-level pending reviews | Narrow `oauth_investigation_run_review_state` view |
| Stage-level pending reviews | `oauth_investigation_stage_runs.review_state` |
| Latest published guide pointer | Greatest `version_number` in `oauth_guide_versions` |

API role reads must respect the existing column-level run grants and review-state view. In particular, never use `SELECT r.*` or request worker/lease columns as `oauth_api`. Use explicit selected columns and the narrow view for investigation-level review JSON.

## Scope and implementation boundary

- No schema migration or database permission change is required.
- Existing public-read RLS behavior is retained and must be disclosed accurately.
- API 2/3 response construction, cursor encoding/decoding, query validation, and FastAPI route implementation remain future application work in Phase A.4.2.
- Tests in this blocker validate the read projection against disposable PostgreSQL 17 fixtures and validate the frozen contract assumptions. They do not claim end-to-end HTTP routes already exist.
