# Phase 1I.6.1.4 — Isolated PostgreSQL 17 validation

## Test environment
- Disposable GitHub Actions PostgreSQL 17.11 service container.
- Synthetic role stubs: anon, authenticated, service_role.
- pgcrypto installed only inside the ephemeral database, in schema extensions.
- No Supabase, Railway, WeWeb or JobOS connection.

## Execution sequence
1. Bootstrap prerequisites.
2. Apply the approved Phase 1I.6.1.3 Migration 003 candidate.
3. Assert nine tables, five functions, one review-state view, RLS on all nine tables, role attributes, ownership, grants and protected columns.
4. Run Python contract and canonicalization tests.
5. Execute the matching rollback candidate.
6. Assert OAuth objects and roles are removed while the pre-existing test schemas, pgcrypto functions and Supabase role stubs remain.

## Important
The first workflow attempt exposed a SQL parse issue in CASE expressions within oauth_append_event. It also exposed a CI shell-pipeline issue: piping psql through tee without pipefail masked failures. Both are corrected in the follow-up commit; only the rerun with strict shell failure propagation is authoritative.

The current runtime assertions do not yet cover every dynamic event payload, worker lease attack case, review concurrency case or full guide publication path. Those are separate integration-test increments after the migration itself is proven to apply and roll back.
