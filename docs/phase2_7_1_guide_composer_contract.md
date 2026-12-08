# Phase 2.7.1 — Guide Composer Contract and Input Reconciliation

Status: implementation candidate; not merged or deployed.

## Frozen Guide JSON v1.0 source

The Phase 2.7.1 implementation is governed by the user-frozen Guide JSON Contract Baseline v1.0. The supplied JSON Schema artifact is Draft 2020-12, contains the exact 18 required root properties, and has SHA-256:

`58ca81d15eb4996ba37824d683e3ddce8b1e84d658b7a4f65fdcb8e94828c2d9`

The supplied artifact did not yet encode the final root-only `additionalProperties: false` decision. The repository now contains the corrected, versioned artifact at `docs/schemas/oauth-guide-1.0.schema.json`. `apply_frozen_guide_schema_rules` also checks the 18-property inventory and required list and applies the root-only correction when needed. It does not close nested objects. In particular, `evidence_summary[].applicability` remains exactly an open `{"type":"object"}`.

No other nested strictness is introduced by this phase.

## Trusted input boundary

`GuideCompositionInput` is a typed snapshot assembled from the existing database records. The language model is not permitted to provide or override this input snapshot.

- Application identity is loaded from `oauth_applications`.
- Scenario data is loaded from `oauth_investigations.scenario_input`.
- The six upstream stage artifacts are selected by latest attempt and represented with their stage-run IDs, attempt numbers, statuses and output JSON.
- Sources are loaded from `oauth_guide_sources`, including source authority, retrieval status, excerpt, hash and metadata.
- Claims are loaded from `oauth_evidence_claims`, including normalized evidence references and optional test-run linkage.
- Tests are loaded from `oauth_test_runs`, including the persisted plan, execution result, assertions, artifacts and browser metadata.

The contract rejects duplicate stage/source/claim/test identifiers, missing upstream stages, cross-application stage artifacts, dangling source/test references, unsupported source citations, quotations not found in stored excerpts, and mismatches between Stage 4–6 output JSON and normalized records.

## Stage 3 mapping

Stage 3 uses `managed_oauth_lookup.output.v1` and has an overloaded `unsupported` value. The mapping distinguishes no identity-matched toolkit from a matched toolkit that lacks OAuth2 by checking whether the validated `toolkit` object exists:

| Stage 3 condition | Guide lookup status | Availability |
|---|---|---|
| Validated toolkit with OAuth2 | `found` | `available` |
| Validated toolkit without OAuth2 | `found` | `unavailable` |
| No identity-matched toolkit | `not_found` | `unavailable` |
| Ambiguous identity match | `partial` | `unknown` |
| Failed/blocked stage or unknown contract | `error` | `unknown` |

A failed Stage 3 is allowed to degrade to `lookup_status=error` and unknown availability; other failed or skipped upstream stages block the input snapshot. `custom_oauth_app_required` is derived only from Stage 3's explicit `provider_side_oauth_setup_required` boolean. If Stage 3 returns null or omits it, the guide value remains `unknown`. Scenario compatibility remains `unknown` because Stage 3 does not establish scenario-specific compatibility.

## Important implementation boundary

This phase adds only Pydantic input contracts, deterministic reconciliation helpers and unit tests. It does not invoke OpenAI, create a guide draft, persist Stage 7 output, activate the worker, change API routes, or modify Supabase/WeWeb. Guide output composition, full output-model validation, Stage 7 persistence and subsequent validation/publication remain separate work.

## Test coverage added

- Valid input snapshot.
- Missing upstream stage.
- Unknown source reference.
- Source URL mismatch.
- Quote absent from persisted excerpt.
- Non-official/unretrieved evidence source.
- Dangling test-run reference.
- Wrong Stage 5/6 stage linkage.
- Application identity mismatch.
- Unknown input properties.
- Stage 3 status mapping, including overloaded unsupported states.
- Root-only schema strictness and open applicability object.
- Stage 4 claims and Stage 5/6 tests reconciled against normalized records.
