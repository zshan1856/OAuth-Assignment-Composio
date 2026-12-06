# Phase 1I.6.1.4 — Isolated PostgreSQL 17 Migration Validation

**Status: PASSED for migration application, core database/security assertions, focused runtime smoke tests and rollback.**

## Execution evidence

- GitHub Actions run: [PostgreSQL 17 Migration Validation #5](https://github.com/zshan1856/OAuth-Assignment-Composio/actions/runs/47667714234)
- Commit under test: `931dd19bb29a3d4eca6d6bb52548d38c15de2fa3`
- PostgreSQL image: `postgres:17.11`
- Final workflow conclusion: `success`
- Error scan of final job logs: no PostgreSQL errors.
- Retained CI artifact: `postgres17-migration-validation-47667714234` (expires 2027-01-05).

## Passed checks

### 1. Migration and schema

- Approved Phase 1I.6.1.3 Migration 003 executed and committed in a disposable PostgreSQL 17.11 database.
- Exactly nine approved OAuth tables created.
- Exactly five approved OAuth functions created.
- The narrow investigation-level review-state view created.
- RLS enabled on all nine OAuth tables.
- 29 expected OAuth policies present.

### 2. Roles, ownership and privileges

- `oauth_api` and `oauth_worker` are LOGIN, NOSUPERUSER and NOBYPASSRLS.
- `oauth_function_owner` is NOLOGIN, NOSUPERUSER and NOBYPASSRLS.
- All five SECURITY DEFINER functions and the review-state view have the expected function-owner ownership.
- The function owner does not own OAuth tables and does not retain CREATE on `private`.
- The API cannot select protected run metadata.
- API/worker direct mutation privileges on events and published guides are absent.
- The Supabase baseline role stubs have no OAuth table privileges.
- Function EXECUTE grants match the API/worker split.

### 3. Runtime smoke tests

The PostgreSQL smoke script successfully exercised:

- Worker run claim and lease renewal.
- Event append with database-allocated sequence number.
- Exact event replay returning the original sequence.
- Publication of a JSONB guide with exactly 18 root properties.
- Investigation-level `review.required` storage.
- Transition to `needs_review`.
- API completion of a `single_select` review.
- Worker re-claim after review completion, with a higher lease generation and rotated capability.
- Direct worker mutation of an immutable published guide was denied.

### 4. Python contract tests

- 7/7 repository Python tests passed.
- Canonical request serialization tests cover UUID normalization, object-key order, array order, UTF-8 Unicode, explicit null dismissal, complete-response object requirements and NaN rejection.

### 5. Rollback

- The explicit rollback candidate executed successfully without `CASCADE`.
- All nine OAuth tables, five functions, the review-state view and three OAuth roles were removed.
- The pre-existing `private` and `extensions` schemas, pgcrypto functions and `anon`, `authenticated`, `service_role` role stubs remained.
- Post-rollback assertions passed.

## Defects found and corrected during validation

1. A PL/pgSQL CASE expression in the event contract validator required explicit parentheses.
2. The final ownership assertion accidentally included the review view when checking table ownership; it now filters to base tables.
3. Rollback needed to remove two cross-table RLS policies before dropping the referenced runs table. This was corrected explicitly; no `CASCADE` was introduced.
4. CI initially masked psql failures because of a `tee` pipeline. The workflow now uses Bash with `pipefail`, so SQL errors fail the job.
5. A JSONB key-count assertion in the runtime smoke test was changed to use `jsonb_object_keys`, which is supported by PostgreSQL.

## Scope limitations — not yet covered

This successful run is not a substitute for the remaining application integration tests. It does not yet prove:

- Concurrent worker claims and lease-renewal races across independent sessions.
- First-valid-response-wins under two simultaneous review responses.
- Every valid/invalid payload combination for all 38 event types.
- Every stale, expired, wrong-worker, wrong-generation and wrong-capability attack case.
- Repository atomicity for source/evidence/test domain writes with event persistence.
- Full nested FastAPI/Pydantic guide validation.
- End-to-end FastAPI worker orchestration, browser execution and WeWeb integration.

These are focused follow-on tests; they do not reopen the approved nine-table/five-function/nine-stage architecture.

## Isolation confirmation

The workflow used only its ephemeral GitHub Actions PostgreSQL service container and synthetic data. It did not connect to or modify Supabase, Railway, WeWeb or JobOS.

**Conclusion:** the PostgreSQL 17 environment blocker is resolved. Migration 003 and its rollback have passed real PostgreSQL 17.11 execution, structural/security assertions and the focused runtime smoke suite. The remaining Phase 1 work is application-level integration and targeted concurrency/adversarial testing.
