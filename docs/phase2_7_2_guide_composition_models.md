# Phase 2.7.2 — Guide Composition Models and Structured Output

Status: implementation candidate; not merged or deployed.

## Contract source of truth

The only source of truth for the final guide shape is the frozen
`docs/schemas/oauth-guide-1.0.schema.json` artifact from Phase 2.7.1.
The new `guide_composition_models.py` builds Pydantic v2 models from that
schema at import time rather than maintaining a second manually written copy.

The generated `GuideDocument` validates the complete 18-property guide. It
preserves the frozen root-only `additionalProperties: false` rule and JSON
Schema's default open behavior for nested objects that do not explicitly close
their properties. In particular, `evidence_summary[].applicability` remains
an open object. Requiredness, enums, constants, nullability, arrays, numeric
minimums and supported formats are derived from the committed schema.

Optional properties omitted by the input remain omitted when serialized;
they are not silently converted into null values.

## Composer / backend ownership boundary

The LLM-facing `GuideComposerDraft` contains only these nine narrative and
instructional sections:

- `overview`
- `estimates`
- `prerequisites`
- `oauth_configuration`
- `setup_steps`
- `approval`
- `blockers`
- `agent_vs_human`
- `limitations`

The following nine root sections are reserved for trusted backend assembly:

- `schema_version`
- `application`
- `scenario`
- `managed_auth`
- `readiness`
- `testing`
- `sources`
- `evidence_summary`
- `metadata`

This prevents the model from inventing canonical IDs, application/scenario
identity, managed OAuth lookup results, readiness scores, test outcomes,
source/evidence records, counts, guide version, timestamps or generation
metadata. Backend-owned fields are supplied by deterministic repository
logic and are validated together with the model-authored sections.

## Structured output interface

`guide_composer_json_schema()` exposes the JSON Schema generated from the
composer-only Pydantic model. It is intended as the constrained output contract
for the future composer integration. It is deliberately not the complete
published Guide JSON Schema and does not authorize the model to emit the
backend-owned sections.

The frozen Guide JSON Schema intentionally does not blanket-close nested
objects. Therefore this phase does not claim that its schema is compatible with
an API provider's most restrictive `strict: true` structured-output profile.
Provider-specific schema adaptation, if required, must be a separate reviewed
change and must not mutate the frozen publication contract.

## Deterministic assembly

`assemble_guide_document(composer_payload, backend_fields)`:

1. Validates the composer payload against `GuideComposerDraft`.
2. Requires the backend payload to contain exactly the nine backend-owned keys.
3. Merges backend-owned values over no model-provided values (model attempts to
   supply those keys are rejected by the draft model).
4. Validates the complete result against `GuideDocument`.
5. Returns JSON-safe data while preserving omitted optional properties.

`validate_guide_document` validates an already assembled complete guide.
Neither function persists data or invokes external services.

## Scope exclusions

No OpenAI request, Stage 7 worker activation, stage-run write, guide-version
insert, API route, migration, database mutation, WeWeb change, Railway
deployment, PR merge or publication is performed in this phase.

## Tests

`tests/test_guide_composition_models.py` checks the frozen root inventory,
required root fields, root unknown-property rejection, nested open-object
behavior, open applicability, composer/backend field separation, deterministic
assembly, and complete-document validation.
