# Phase B — Evidence & Guide Integrity

Status: implementation in progress on `phase-b-evidence-guide-integrity`.

Base commit: `640a6596116b19f705f6c1dc8d01a2e30f01f7bf`.

## Scope and frozen boundaries

Phase B addresses evidence extraction diagnostics and quality, bounded documentation excerpt coverage, deterministic Guide Composer support constraints, Stage 8 source-support integrity, regression coverage, and full CI validation.

It does not change database schema, migrations, Guide JSON v1.0, the nine-stage pipeline, specialist-agent layers, API operations, event types, or production runtime configuration. It does not enable the worker, deploy, publish a guide, or rerun any historical Notion investigation.

## Implementation notes

- B1: Stage 4 records individual rejected-claim diagnostics in its existing `output_json`, with proposed claim index, a valid claim key when available, and a deterministic category. Normalized evidence-claim rows continue to contain accepted claims only.
- B2: Stage 4 prompt requires one atomic provider fact per claim; deterministic sentence-boundary validation rejects multi-sentence claims. Exact extractive quote validation remains unchanged.
- B3: Stage 2 selects relevant OAuth/configuration/registration/approval sentences across long parsed pages within the existing 4,000-character excerpt bound. It persists an explicit truncation flag in existing JSONB metadata and Stage 2 output; Stage 4 validates and preserves that flag.
- B4: Stage 7 adds a deterministic pre-assembly check that material OAuth instructions and blockers cite valid claims from the trusted snapshot. Unsupported material assertions fail composition rather than being emitted as a completed draft.
- B5: Stage 8 emits a high-severity finding when a Stage 2 provider-documentation source has no validated evidence-claim support. Stage 3 Composio managed-auth directory sources remain in the reconciled source set but are evaluated through the managed-auth mapping, not provider-documentation claims; they are not silently dropped.
- B6: Regression tests are added for rejection categories, atomic claims, long-page excerpt sampling, unsupported composer flows/blockers, and unsupported source records.
- B7: Pending targeted tests, full Python suite, PostgreSQL 17 CI, review, and PR preparation.

## Validation status

Python syntax compilation has passed for the modified source and test files.

The local runtime cannot currently collect the Python tests because `psycopg==3.3.9` is absent. Installing project dependencies is blocked because this environment cannot resolve the package index. This is an environment limitation, not a test pass or a project test failure. Full validation remains pending.
