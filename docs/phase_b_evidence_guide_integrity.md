# Phase B — Evidence & Guide Integrity

Status: implementation complete; automated validation passed on `phase-b-evidence-guide-integrity`. Pull request #77 remains open and unmerged pending final review.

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
- B7: PostgreSQL 17 CI validation passed; final PR review and readiness transition remain separate from implementation validation.

## Validation status

GitHub Actions Run #771 completed successfully against commit `98c7fe2e1e618ddd55ccbf825f051a314b53a9a1`. Follow-up Run #776 also completed successfully against the current PR head `7ef514f457adda117b6b44d5f010863e580e1b74`, including the added atomic-claim abbreviation, version/URL, and multi-sentence regression tests.

- Python contract and idempotency suite: 568 tests passed; 5 skipped; no failures.
- PostgreSQL 17.11 migration, schema/security, runtime smoke, and integration validation passed.
- API and worker Docker builds passed.
- Worker idle startup/shutdown, concurrent worker/API checks, RLS and cross-workspace capability tests, and rollback assertions passed.
- The Stage 8 synthetic pipeline regression and both provider-documentation/Composio managed-auth source-support regression tests passed.

Runs: https://github.com/zshan1856/OAuth-Assignment-Composio/actions/runs/48870037268 (initial Phase B validation); https://github.com/zshan1856/OAuth-Assignment-Composio/actions/runs/48887705224 (current PR-head follow-up validation).

The earlier local test-collection limitation caused by the unavailable `psycopg==3.3.9` package is superseded for CI validation by the successful PostgreSQL 17 workflow above; it was not represented as a local test pass.

## Operational status and remaining gates

The Phase B changes remain in open PR #77 and have not been merged or deployed. No production database writes, worker enablement, Guide publication, or historical Notion investigation reruns were performed as part of this phase.

Before merge, complete the final PR review and obtain explicit merge authorization. Deployment and production operations require their own explicit authorization.
