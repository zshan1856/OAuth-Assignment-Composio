# Phase 2.7.3 — Guide Composition Orchestration

Status: implementation candidate; not merged or deployed.

## Objective

Compose the Stage 7 guide draft from the authoritative Stage 1–6 snapshot, while keeping model-authored narrative separate from deterministic backend-owned fields. Persist only the complete validated draft in the existing `guide_composition` stage run's `output_json`.

## Data authority and reconciliation

- `load_guide_composition_input` reads the run, application identity, scenario input, latest attempt for each of the six upstream stages, and normalized source/claim/test rows using the current worker lease in one short transaction. It uses only existing tables and performs no writes.\n- `GuideCompositionInput` is the trusted, typed snapshot boundary from Phase 2.7.1.
- The six upstream stage artifacts and normalized source, evidence-claim, and test rows must reconcile before composition.
- Normalized database rows are authoritative for source, claim, and test identities and persisted values. Stage outputs are used to verify ownership, provenance, and consistency, not to overwrite normalized records.
- Stage 3 managed OAuth status is mapped deterministically through `map_managed_oauth`; ambiguity and failure remain unknown rather than being promoted to a positive or negative claim.
- Planned tests remain distinct from executed tests. A planned or running test is never reported as passed.
- Composer-owned sections are generated from the trusted context. Backend-owned sections are built from validated identity, scenario, managed-auth, source, claim, and test records.

## Output and persistence

The complete document is validated using the Phase 2.7.2 `GuideDocument` generated from the frozen Guide JSON v1.0 schema. The output is stored in the existing Stage 7 stage-run `output_json` field with a composition contract version and generation metadata. The persistence helper requires the caller's current in-memory worker lease and runs inside the existing lease-fenced transaction. It only finalizes a completed Stage 7 attempt. If upstream state requires review, the helper fails closed because a `stage.needs_review` event must be causally linked to an existing `review.required` event; this phase does not create review records.

This is a Stage 7 draft only. It does not call the Stage 9 publication function or insert into `oauth_guide_versions`.

## Boundaries

- No schema, migration, table, function, API endpoint, route, or framework additions.
- No change to the frozen Guide JSON contract or the Phase 2.7.1/2.7.2 contracts.
- No worker registration or queue activation.
- No live Supabase writes, deployment, WeWeb change, or publication.
- The composition function accepts a model-generation callable. A live OpenAI transport and production worker registration are deliberately not introduced here; they require their separately scoped implementation and runtime validation.

## Acceptance criteria

1. The repository loader selects the latest attempt per upstream stage and rejects missing, non-terminal, malformed, or cross-run data.\n2. A mismatched or incomplete Stage 1–6 snapshot is rejected before model generation.
3. The composer receives only a bounded JSON-safe trusted context and the composer-only schema.
4. Composer output cannot supply backend-owned root sections.
5. Backend-owned sections derive only from the validated snapshot.
6. Planned and executed test records are represented separately and accurately.
7. The merged document validates against the frozen Guide JSON schema.
8. Stage 7 persistence updates only the existing stage-run `output_json` under the current lease and appends a matching `stage.completed` event. Review-required output is not finalized by this helper.
9. No guide version is published.
