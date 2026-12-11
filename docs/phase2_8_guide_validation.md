# Phase 2.8 — Guide Validation

Status: implementation candidate on the Stage 8 branch; not merged or deployed.

## Objective

Validate the unpublished Stage 7 guide draft deterministically against the frozen OAuth Guide JSON v1.0 contract and the exact persisted Stage 1–6 evidence snapshot. Stage 8 does not rewrite the guide, call a model, or publish a guide version.

## Validation boundary

- The frozen packaged `oauth-guide-1.0.schema.json` remains the structural source of truth through `validate_guide_document`.
- The Stage 7 output must be completed and use `guide_composition.output.v1`.
- The Stage 7 input snapshot fingerprint is recomputed from the current lease-fenced Stage 1–6 snapshot. A changed snapshot blocks validation.
- The guide's `metadata.investigation_run_id`, source count, claim count and guide version are checked against the current run and guide content.
- Source keys, URLs, domains, authority, supporting claim keys and claim provenance are reconciled with persisted normalized records. A Stage 2 provider-documentation source with no validated evidence claim receives a high-severity `source_without_validated_claim_support` finding and prevents a valid publication outcome. Stage 3 Composio managed-auth directory sources remain in the reconciled source set but are evaluated through the managed-auth mapping, not provider-documentation claims.
- Claim source keys, evidence level, confidence, verification state and claim-to-test references must match the persisted records.
- Every claim-key reference throughout the guide must resolve.
- Executed test references must resolve to persisted test rows; planned/running tests cannot be represented as executed or passed. The guide test summary must reconcile with all persisted test rows.
- Setup-step identifiers and dependencies must be unique, resolvable and acyclic.
- Required and optional OAuth scopes must not duplicate or overlap.
- Material OAuth instructions (supported flows, redirect rules, required scopes/credentials, approval requirements and sensitive setup actions) must link to evidence claims; unsupported assertions become review findings.
- Contradictory claims and credentials that appear to represent secret material but are marked non-sensitive become blocking findings.
- Unverified, inferred, conflicting and unknown states are preserved as validation findings; the validator does not upgrade evidence.

## Outcomes

Stage 8 stores a JSON result in the existing `guide_validation` stage run `output_json`:

- `valid`: structural and integrity checks passed without blocking findings; the stage completes.
- `needs_review`: high or critical semantic findings exist; the stage is persisted as blocked and the orchestrator returns `needs_review`.
- `invalid`: a deterministic structural or provenance check failed; the stage is persisted as blocked.
- Infrastructure or unexpected execution failures are represented by the existing `stage.failed` lifecycle event where the failure occurs inside an active Stage 8 attempt.

The output includes the SHA-256 of the validated guide, the Stage 7 stage-run reference, deterministic findings, and severity counts. It does not copy or mutate the Stage 7 guide JSON.

## Persistence and security

- Uses the existing `oauth_investigation_stage_runs.input_json` and `output_json` columns.
- Inserts only the existing worker-granted stage-run columns; terminal writes update only `output_json` and `updated_at`.
- Uses the existing event append routine and event types (`stage.started`, `stage.completed`, `stage.blocked`, `stage.failed`).
- Reads and writes are lease-fenced. No database transaction is held during model, browser, HTTP or provider activity; Stage 8 performs no network activity.
- No schema migration, table, column, grant, function, event type or publication write is introduced.
- No OpenAI call, live Supabase mutation, deployment or provider OAuth action is performed.

## Orchestration

When an explicit Stage 7 composer is injected into the canonical builder, Stage 7 and deterministic Stage 8 are registered together. Stage 9 remains separately injected and the default worker registry remains fail-closed. A Stage 8 `needs_review` or `blocked` result stops the pipeline before publication.

## Acceptance criteria

1. The frozen Guide JSON schema is enforced without changing it.
2. Stage 7 must be completed and its upstream snapshot fingerprint must still match.
3. Guide identity and metadata counts must reconcile with the active investigation.
4. Source, claim, test and all internal cross-reference provenance must reconcile with persisted Stage 1–6 data.
5. Planned tests cannot be reported as executed or passed; test summaries must reconcile exactly.
6. Setup dependencies must be valid and acyclic; required and optional scopes cannot overlap.
7. Unsupported material OAuth instructions and contradictory evidence must produce review findings.
8. Security-sensitive credential descriptions cannot be marked non-sensitive.
9. Findings and severity counts are deterministic and stored in the existing Stage 8 stage-run output.
10. Stage 8 lifecycle writes use existing events and worker column grants only.
11. No guide version is published; Stage 9 remains fail-closed.
