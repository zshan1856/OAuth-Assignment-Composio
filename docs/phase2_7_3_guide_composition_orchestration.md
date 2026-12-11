# Phase 2.7.3 — Guide Composition Orchestration

Status: implementation candidate on the Stage 7 branch; not merged or deployed.

## Objective

Compose the Stage 7 guide draft from the authoritative Stage 1–6 snapshot, while keeping model-authored narrative separate from deterministic backend-owned fields. Persist only the complete validated draft in the existing `guide_composition` stage run's `output_json`.

## Data authority and reconciliation

- `load_guide_composition_input` reads the run, application identity, scenario input, latest attempt for each of the six upstream stages, and normalized source/claim/test rows using the current worker lease in one short transaction. It requires each selected upstream stage to be completed, filters test rows to the selected Stage 5 attempt, and performs no writes.
- The Stage 7 input record stores upstream stage references, row counts, and a SHA-256 fingerprint of the full validated snapshot. Active retries compare the fingerprint and resume with the original stage-start event; a changed snapshot blocks rather than silently switching inputs. A completed draft is reused only when its input fingerprint still matches.
- `GuideCompositionInput` is the trusted, typed snapshot boundary from Phase 2.7.1.
- The six upstream stage artifacts and normalized source, evidence-claim, and test rows must reconcile before composition. Stage 1's resolved identity is checked against the investigation; Stage 2/3 source lists are checked against the exact persisted source rows; tests are filtered to the selected latest Stage 5 attempt.
- Normalized database rows are authoritative for source, claim, and test identities and persisted values. Stage outputs are used to verify ownership, provenance, and consistency, not to overwrite normalized records.
- Stage 3 managed OAuth status is mapped deterministically through `map_managed_oauth`; ambiguity and failure remain unknown rather than being promoted to a positive or negative claim.
- Planned tests remain distinct from executed tests. A planned or running test is never reported as passed.
- Composer-owned sections are generated from the trusted context. Backend-owned sections are built from validated identity, scenario, managed-auth, source, claim, and test records.

## OpenAI structured-generation adapter

`OpenAIStructuredComposer` implements the existing injected composer callable using the OpenAI Responses API. It is not registered with the worker and is not invoked automatically.

- The API key and model are supplied explicitly or loaded from `OPENAI_API_KEY` and `OPENAI_GUIDE_MODEL`.
- The example guide model is `gpt-6.2-sol`. Model selection remains configurable; a credential-backed smoke test is still required to validate account access and Structured Outputs compatibility.
- The adapter explicitly sets `reasoning.effort=medium` and caps generated output at 12,000 tokens (90-second timeout; 128 KiB response limit). These are bounded defaults, not a claim that every guide will fit; incomplete output is rejected rather than persisted.
- Developer instructions are sent as the first `developer` message, before the untrusted evidence/context `user` message. This follows the current GPT-6.2 Responses guidance and keeps source excerpts from becoming higher-priority instructions.
- The provider schema projection removes the unsupported JSON Schema `uri` format constraint from URL string fields only. The frozen Guide JSON Schema and Pydantic `AnyUrl` validation retain URL validation after generation.
- The request uses `store: false`, a bounded timeout, a response-size limit, and strict JSON Schema structured output.
- Only the reconciled composer context and the nine composer-owned sections schema are sent. Backend-owned fields are never requested from or accepted from the model.
- A provider-specific schema copy closes composer-owned object shapes and marks their declared fields required for strict output. The frozen Guide JSON Schema and its nested semantics are not modified.
- The adapter parses exactly one JSON object, rejects refusals, incomplete output, unexpected fields and malformed responses, and returns it to the existing Pydantic assembly/validation boundary.
- Provider HTTP bodies and credentials are not exposed in exception messages. Stable error codes distinguish timeout, rate limit, provider unavailability, invalid response and schema incompatibility.
- The adapter makes one request only; it does not retry billable generation calls automatically.
- Tests inject a fake request callable. No live OpenAI request or credential is used by the test suite.

## Output and persistence

The complete document is validated using the Phase 2.7.2 `GuideDocument` generated from the frozen Guide JSON v1.0 schema. The output is stored in the existing Stage 7 stage-run `output_json` field with a composition contract version and generation metadata. The persistence helper requires the caller's current in-memory worker lease and runs inside the existing lease-fenced transaction. Stage-run input references and the full-snapshot fingerprint are written at insert time using only the worker-granted columns; active retries resume against those exact upstream inputs. Upstream attempts marked blocked or needs_review are rejected before generation; Stage 7 records an existing `stage.blocked` or `stage.failed` outcome when its own prerequisites or generation fail. This phase does not create review records.

This is a Stage 7 draft only. It does not call the Stage 9 publication function or insert into `oauth_guide_versions`. The existing event append routine projects stage status, start/completion timestamps, and failure details from `stage.started`, `stage.completed`, `stage.blocked`, and `stage.failed` events. Stage 7 updates only the worker-granted `output_json` and `updated_at` columns in the same lease-fenced transaction as its terminal event; it adds no grants or migrations. A failed upstream snapshot is recorded as `stage.blocked`; provider or schema failures are recorded as `stage.failed` with the frozen internal error envelope.

## Boundaries

- No database schema, migration, table, function, API endpoint, route, or framework additions. The frozen Guide JSON Schema is packaged with the Python runtime and checked byte-for-byte against its documented artifact.
- No change to the frozen Guide JSON contract or the Phase 2.7.1/2.7.2 contracts.
- Stage 7 is registered by the canonical orchestrator only when a composer callable is explicitly injected. The default registry remains incomplete; Stages 8–9 remain fail-closed.
- No queue activation or live model request is performed by the test suite.
- No live Supabase writes, deployment, WeWeb change, live OpenAI call, or publication.
- The OpenAI adapter is available for explicit dependency injection and mocked validation only. The optional `OPENAI_GUIDE_MODEL` example uses `gpt-6.2-sol`; model access and strict Structured Outputs compatibility still require a credential-backed smoke test before runtime use.
- Managed OAuth ambiguity/unavailability is retained as an unknown status and explicit limitation; it does not by itself block a guide draft. Upstream stages marked blocked or needs_review do block composition.

## Acceptance criteria

1. The repository loader selects the latest attempt per upstream stage and rejects missing, non-terminal, malformed, or cross-run data.
2. A mismatched or incomplete Stage 1–6 snapshot is rejected before model generation.
3. The composer receives only a bounded JSON-safe trusted context and the composer-only schema.
4. Composer output cannot supply backend-owned root sections.
5. Backend-owned sections derive only from the validated snapshot.
6. Planned and executed test records are represented separately and accurately.
7. The merged document validates against the frozen Guide JSON schema.
8. Stage 7 persistence writes the existing stage-run `output_json` under the current lease and appends a matching `stage.completed` event; the existing event projection owns status and timestamps. No worker grants or schema migrations are added. Upstream review/blocked states are rejected before generation.
9. The OpenAI adapter sends strict structured output requests, enforces bounded request/response handling, sanitizes provider failures, and is tested without live API calls.
10. No guide version is published.


## Phase B evidence-support guard

The composer prompt explicitly requires evidence claim keys for supported OAuth flows, material OAuth instructions and blockers. A deterministic pre-assembly guard independently verifies that every supported flow, redirect rule, required/optional scope, required credential, approval requirement, blocker, and sensitive setup action has at least one evidence claim key belonging to the trusted Stage 1–6 claim snapshot. Missing or unknown claim references fail Stage 7 with the stable error `composer_material_support_missing`; they are not silently converted into unsupported provider facts.
