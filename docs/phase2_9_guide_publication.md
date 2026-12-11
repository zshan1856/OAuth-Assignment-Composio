# Phase 2.9 — Guide Publication

Status: Stage 9 implementation candidate.

## Objective

Publish only the exact Stage 7 guide draft that Stage 8 validated as `valid`. Store the immutable published document in the existing `private.oauth_guide_versions.guide_json` JSONB column and expose the published version metadata through the Stage 9 stage-run output.

## Eligibility and provenance

- The latest Stage 7 `guide_composition` attempt and Stage 8 `guide_validation` attempt must both be completed.
- Stage 7 must carry `guide_composition.output.v1` and `composition_status=completed`.
- Stage 8 must carry `guide_validation.output.v1` and `validation_status=valid`. `needs_review`, `invalid`, failed, blocked or missing results cannot publish.
- Stage 8's input Stage 7 run ID, attempt number and guide SHA-256 must match the exact Stage 7 attempt and guide being published. Its upstream snapshot fingerprint must match the Stage 7 snapshot fingerprint.
- Stage 8's validated Stage 7 reference and output guide hash must match the exact draft.
- The guide is revalidated against the frozen OAuth Guide JSON v1.0 schema before publication.
- The Stage 9 transaction re-reads and rechecks the exact Stage 7/8 records immediately before the publication function call.

## Persistence, versioning and idempotency

- Uses the existing `private.oauth_publish_guide` SECURITY DEFINER function and existing `private.oauth_guide_versions` table. No direct worker INSERT/UPDATE/DELETE grant is added.
- The existing function checks the `oauth_worker` session, current lease identity/generation/capability, guide structure/schema version, draft JSONB hash, application identity and run identity. It injects canonical application ID, source run ID and the next guide version into the final JSONB document.
- The database function locks the investigation while assigning `max(version_number)+1`; the existing unique constraint remains the final version uniqueness guard.
- PostgreSQL computes the draft hash from `jsonb::text` inside the same transaction, matching the existing function contract rather than relying on Python JSON serialization.
- The immutable guide insert, Stage 9 `output_json` write and existing `stage.completed` event append happen in one short lease-fenced transaction. A rollback therefore cannot leave a published version without its completed Stage 9 lifecycle record.
- A completed Stage 9 attempt with the same input fingerprint is reused on retry. It does not allocate another guide version.
- The published JSON is read back from `oauth_guide_versions` and returned in the Stage 9 output. The table remains the canonical publication record.

## Lifecycle and orchestration

**Publication policy:** automatic after deterministic Stage 8 validation. Human review remains available earlier in the investigation when identity or evidence cannot be resolved; it is not a second publication authorization step.

- Uses only existing `stage.started`, `stage.completed` and `stage.failed` event types and the existing append routine.
- Stage 9 is registered by the canonical orchestrator as a non-overridable deterministic publisher. It runs automatically after Stage 8 returns `completed`; it does not require a separate user approval or environment-wide publication flag.
- The Stage 9 publisher itself fails closed: missing, incomplete, blocked, failed, stale, or hash-mismatched Stage 7/8 records return blocked/failed without creating a guide version.
- No database schema, table, column, function, grant, RLS policy, API route or event type is added.
- No live Supabase write, production migration, Railway deployment, provider OAuth action or external API request is performed.

## Acceptance criteria

1. Only a completed Stage 7 draft paired with a completed Stage 8 `valid` result can publish.
2. Stage 7/8 run references, attempt numbers, guide hash and upstream snapshot fingerprint reconcile exactly.
3. The published JSON is stored in `oauth_guide_versions.guide_json` with canonical application/run/version metadata and a database-computed content hash.
4. Version assignment is serialized per investigation and protected by the existing unique constraint.
5. Publication, Stage 9 output and terminal event are atomic under the current worker lease.
6. Replaying a completed Stage 9 attempt returns the same published version and creates no duplicate row.
7. Non-valid Stage 8 outcomes cannot create a guide version.
8. Existing worker grants and all frozen database/event contracts remain unchanged.
