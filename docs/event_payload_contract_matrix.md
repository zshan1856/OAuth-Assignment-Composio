# Persisted Event Payload Contract Matrix — Migration 003 Baseline

Status: **Source-grounded contract inventory; user-approved safe deferral (2026-12-07) for unrecovered semantic schemas.** The 20 event types with empty required-key arrays and other incomplete nested schemas retain their existing Migration 003 validation. Their missing semantic schemas are intentionally deferred until actual FastAPI/worker producer implementations and representative payloads are available. No invented payload fields or new SQL validation are authorized by this deferral. Prepared from the event type CHECK constraint and `oauth_append_event` in Migration 003, plus the separate public API 5 projection contract. No migration or runtime behavior is changed by this document.

## 1. Purpose and boundary

This document separates three things that must not be conflated:

1. **Persisted envelope contract:** the exact 14-field event envelope accepted by `oauth_append_event` and stored in `oauth_investigation_events`.
2. **Persisted payload acceptance contract:** event-specific required keys and additional checks currently enforced by Migration 003.
3. **Public API 5 projection:** the separate allowlist/redaction rules in `docs/api5_run_event_history_redaction_contract.md`.

A field being omitted from API 5 does not mean it is absent from the persisted event. A public allowlist does not define the internal producer schema. Conversely, a field being accepted by PostgreSQL does not make it safe to publish.

This matrix records what the checked-in migration actually enforces. It does not invent missing producer fields, nested structures, enum values or requiredness.

## 2. Frozen envelope

Every persisted event has exactly these 14 top-level fields:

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

Common enforced rules in Migration 003:
- Input is a JSON object with exactly the 14 named fields.
- `producer`, `payload` and `metadata` are JSON objects; `artifact_refs` is a JSON array; `error` is null or an object.
- Producer has exactly `producer_type`, `producer_name`, `producer_version`; all are non-empty strings; producer type is one of `orchestrator`, `ai_agent`, `deterministic_service`, `browser_automation`.
- Each artifact reference has a UUID `artifact_id`, non-empty string `artifact_type`; optional `schema_version` is a string and optional `relationship` is `input`, `output` or `related`.
- Incoming `sequence_number` is the transport sentinel 1. PostgreSQL allocates the persisted per-run sequence.
- `metadata.idempotency_key` is required and non-empty. The database stores it in the dedicated column and adds `request_hash` to persisted metadata.
- A non-null internal `error` object must contain `error_id`, `error_code`, `error_category`, `message`, `retryable`, `retry_after_seconds`, `http_status`, `failed_component` and `details`. The migration validates the UUID/non-empty string/category/boolean/object types; retry-after must be a non-negative number or null; HTTP status must be an integer from 100 through 599 or null; failed component must be string or null. The approved error-category enum is enforced by the function. The public API 5 error object is a different, smaller projection.
- Technical failure events `stage.failed`, `component.failed` and `investigation.error` require the internal error envelope.
- Event type must be one of the 38 frozen event types.
- Event-specific required keys listed below must be present and non-null. These required-key arrays do not, by themselves, reject additional payload keys.

## 3. Required-key matrix — 18 event types with non-empty required-key arrays

The following keys are required by the `v_required` CASE expression in Migration 003. Required means present and non-null; it does not imply that all nested value schemas are fully validated.

| Event type | Required payload keys |
|---|---|
| `stage.started` | `stage_name`, `attempt_number`, `execution_reason`, `started_at` |
| `stage.completed` | `stage_name`, `attempt_number`, `stage_status`, `started_at`, `completed_at`, `duration_ms` |
| `stage.needs_review` | `stage_name`, `attempt_number`, `stage_status`, `review_reason`, `description`, `required_action`, `execution_can_continue` |
| `stage.blocked` | `stage_name`, `attempt_number`, `stage_status`, `blocking_reason`, `description` |
| `stage.failed` | `stage_name`, `attempt_number`, `stage_status`, `failure_reason`, `failed_at`, `retry_eligible` |
| `stage.skipped` | `stage_name`, `stage_status`, `skip_reason`, `description` |
| `component.started` | `component_execution_id`, `component_type`, `component_name`, `component_version`, `attempt_number`, `execution_reason`, `started_at` |
| `component.completed` | `component_execution_id`, `component_type`, `component_name`, `attempt_number`, `execution_status`, `started_at`, `completed_at`, `duration_ms` |
| `component.failed` | `component_execution_id`, `component_type`, `component_name`, `attempt_number`, `execution_status`, `started_at`, `failed_at`, `duration_ms`, `failure_category`, `retry_eligible` |
| `source.discovered` | `source_key`, `url`, `authority`, `relevance` |
| `source.retrieved` | `source_key`, `url`, `retrieval_status`, `http_status`, `content_type` |
| `evidence.claim_created` | `claim_key`, `claim_text`, `evidence_level`, `confidence` |
| `test.completed` | `test_id`, `test_name`, `execution_status`, `duration_ms`, `result` |
| `review.required` | `review_id`, `review_type`, `reason_code`, `title`, `description`, `requested_action`, `required_inputs`, `blocking_scope`, `can_continue_without_resolution`, `created_at` |
| `review.completed` | `review_id`, `review_type`, `resolution`, `decision`, `submitted_inputs`, `resolution_summary`, `completed_at` |
| `review.dismissed` | `review_id`, `dismissal_reason`, `dismissal_summary`, `execution_disposition`, `dismissed_at` |
| `execution.retry_scheduled` | `retry_target`, `attempt_number`, `next_attempt_number`, `retry_reason`, `scheduled_at`, `scheduled_for`, `delay_seconds`, `maximum_attempts` |
| `execution.retry_started` | `retry_target`, `attempt_number`, `started_at`, `retry_reason` |

## 4. The 20 event types with no event-specific required keys

Migration 003 explicitly assigns an empty required-key array to these 20 event types. That is a statement about required-key enforcement, not proof that their semantic payload schemas are empty.

| Event type | Required payload keys | Other source-grounded validation in Migration 003 |
|---|---|---|
| `investigation.created` | None | API role only; dedicated creation path |
| `investigation.started` | None | `execution_mode` must be `initial`, `resume` or `retry` |
| `investigation.needs_review` | None | Run lifecycle projection to needs_review |
| `investigation.completed` | None | Run lifecycle projection to completed |
| `investigation.partial` | None | Run lifecycle projection to partial |
| `investigation.failed` | None | Run lifecycle projection to failed |
| `investigation.cancelled` | None | No additional payload-specific validator found in the inspected function |
| `source.partially_retrieved` | None | Requires `stage_run_id`; `source_record_id` must be UUID |
| `source.inaccessible` | None | Requires `stage_run_id`; `source_record_id` must be UUID |
| `source.failed` | None | Requires `stage_run_id`; `source_record_id` must be UUID |
| `evidence.claim_updated` | None | Requires `stage_run_id`; `claim_id` must be UUID; `verification` uses the frozen verification enum |
| `evidence.claim_conflict_detected` | None | Requires `stage_run_id`; `claim_id` must be UUID; `conflicting_claim_refs` must be an array of UUID strings |
| `test.started` | None | Requires `stage_run_id`; `test_id` must be UUID |
| `test.failed` | None | Requires `stage_run_id`; `test_id` must be UUID |
| `test.skipped` | None | Requires `stage_run_id`; `test_id` must be UUID |
| `artifact.created` | None | `artifact_id` must be UUID |
| `artifact.validated` | None | `artifact_id` must be UUID |
| `artifact.rejected` | None | `artifact_id` must be UUID |
| `investigation.warning` | None | No additional payload-specific validator found in the inspected function |
| `investigation.error` | None | Requires non-null internal error envelope |

For these event types, the checked-in migration does not establish a complete producer payload schema. Do not invent one from the event name or from API 5's public payload allowlist.

## 5. Additional field/value checks currently implemented

The following are checks present in Migration 003 beyond required-key presence. They are listed as implemented checks, not a claim that every field has a complete schema.

### Stage events

- `stage_name` and `blocked_by_stage`, when present, must be one of the nine frozen stage names.
- `attempt_number`, when present, must be an integer greater than or equal to 1.
- `execution_reason`, when present, must be `initial`, `retry`, `resume` or `manual_rerun`.
- `execution_can_continue` and `retry_eligible`, when present, must be booleans.
- `duration_ms`, when present, must be a non-negative integer.
- The migration does not define a complete type/enum schema for every other stage payload field in the required-key list.

### Component events

- `component_type`, when present, must be `ai_agent` or `deterministic_service`.
- `attempt_number`, when present, must be a positive integer.
- `execution_reason`, when present, must be `initial`, `retry`, `resume` or `manual_rerun`.
- `retry_eligible`, when present, must be boolean.
- `duration_ms`, when present, must be a non-negative integer.
- `component.completed` must have `execution_status=completed`; `component.failed` must have `execution_status=failed`.
- A terminal component event that includes `component_version` must match the linked `component.started` event. The terminal field is optional in the current SQL validator.
- The migration does not define a complete nested schema for every other component field.

### Source events

- `source.discovered.authority` must be `official`, `third_party`, `community` or `unknown`.
- `source.retrieved.retrieval_status` must equal `retrieved`.
- Any supplied `retrieval_status` must be one of `discovered`, `retrieved`, `partially_retrieved`, `inaccessible`, `failed` or `invalid`.
- The source URL/title/excerpt and relevance representations do not have a complete field-level schema in the inspected validator.

### Evidence events

- `evidence.claim_created.evidence_level` must be `confirmed_through_testing`, `official_documentation`, `inferred` or `unknown`.
- `evidence.claim_created.confidence` must be `high`, `medium` or `low`.
- `evidence.claim_updated.verification` must be `verified`, `not_verified`, `partially_verified`, `conflicting` or `not_applicable`.
- Conflict references must be an array of UUID strings. Other conflict payload semantics are not fully defined in the inspected validator.

### Test events

- `test.completed.execution_status` must equal `completed`.
- All `test.*` event types require a UUID `test_id`.
- A full test result/assertion schema is not defined by the inspected event validator.

### Review events

- `review.required.required_inputs` must have unique `input_key` values when it is an array.
- `review.completed` and `review.dismissed` cannot be appended by `oauth_worker`; they must use the dedicated `oauth_respond_to_review` path.
- The complete nested schemas for required inputs, submitted inputs, resolution and dismissal fields are not established by the event validator. API 9's request validation is a separate contract.

### Retry events

- `retry_target.target_type` is `component` or `stage`.
- Retry-scheduled component targets require a UUID component execution ID, component name and UUID stage-run ID.
- Retry-scheduled stage targets require a UUID stage-run ID.
- Retry-started component targets require UUID previous/new component execution IDs and UUID stage-run ID.
- Retry-started stage targets require UUID previous/new stage-run IDs.
- Retry-scheduled attempts and delay are integers; next attempt is greater than current; maximum attempts is at least next attempt; schedule timestamps are strings.
- Retry-started attempt is an integer of at least 2 and `started_at` is a string.
- Causal parent must match the corresponding failed event and target. Retry-started must match its scheduled target, next attempt and retry reason.
- The migration does not define the complete timestamp format or retry-reason enum.

## 6. Cross-event causal and ownership invariants

Migration 003 also enforces:
- Source/evidence/test event types require a non-null `stage_run_id`.
- Any non-null `stage_run_id` belongs to the same run.
- A non-null `parent_event_id` must identify an existing event in the same run.
- `stage.completed`, `stage.failed`, `stage.needs_review`, `component.completed`, `component.failed`, `execution.retry_scheduled` and `execution.retry_started` require a causal parent.
- Stage terminal event parent must be the matching `stage.started` event for the same stage-run, stage name and attempt.
- Component terminal event parent must be the matching `component.started` event for the same stage-run and component execution ID.
- `stage.needs_review` parent must be its stage-associated `review.required`.
- Retry schedule parent must match the failed stage/component target; retry start parent must match the scheduled target, next attempt and retry reason.
- Event idempotency is per run. Reusing the same key with different logical content fails; sequence number is excluded from the logical-content hash.

## 7. Public API 5 remains a separate projection

The public contract is `docs/api5_run_event_history_redaction_contract.md`. It intentionally:
- preserves the 14 top-level envelope keys;
- constructs an allowlisted payload per event type;
- returns `artifact_refs=[]` and `metadata={}`;
- maps producer values to controlled public labels;
- builds a fixed safe error projection;
- removes source URLs, excerpts, claim text, test details, review prompts/answers, artifact identifiers and internal failure details.

The API 5 public allowlist must not be reused as the persisted producer schema. In particular, a persisted field can be required internally and intentionally omitted publicly.

## 8. What this document resolves — and what it does not

Resolved by source audit:
- Exact list of all 38 event types.
- Exact 14-field persisted envelope.
- Exact required-key arrays for the 18 event types with non-empty arrays.
- Exact list of 20 event types with empty required-key arrays.
- Additional payload checks and causal/ownership invariants visible in Migration 003.
- Clear separation between internal persistence and public API 5 redaction.

Not resolved from available source:
- Complete semantic payload schemas for the 20 events with empty required-key arrays.
- Complete type/enum/length/format rules for every field in the 18 partially specified events.
- Complete nested schemas for review inputs/answers, retry target/reason, test result, source relevance and failure descriptions.
- Canonical producer-side payload examples for each event type.

**Approved deferral (2026-12-07):** do not block the Phase A.4.2 documentation freeze solely on the absence of producer call sites for the 20 event types with empty required-key arrays or the other identified incomplete nested schemas. Retain the exact existing Migration 003 checks; do not invent fields, tighten SQL validation, or treat the API 5 public allowlist as the persisted producer schema. When FastAPI/worker producers are implemented, define and test each event payload against actual producer call sites and representative fixtures before enabling that producer path. Any required persisted-contract change must be reviewed separately and must preserve the frozen 38 event types and 14-field envelope unless the user explicitly approves a change. This deferral does not mean all 38 semantic payload schemas are complete or fully frozen. No SQL change is included or implied.

## 9. Architecture and implementation boundary

No changes to:
- nine tables;
- five callable database functions;
- eleven API operations;
- nine stages;
- 38 event types;
- 14 persisted envelope fields;
- existing grants, RLS, migrations or queue/lease semantics.

This document is a source-grounded inventory only. It does not authorize changing Migration 003, adding event types, changing the event envelope, adding database objects, modifying Supabase, implementing FastAPI/worker code, merging PRs or deploying.
