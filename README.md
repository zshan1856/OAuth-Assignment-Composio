# OAuth Assignment — PostgreSQL 17 validation

Private repository for the isolated validation harness for the approved OAuth Assignment database baseline.

## Scope
- Disposable PostgreSQL 17.11 GitHub Actions service container.
- Approved Phase 1I.6.1.3 Migration 003 candidate and matching rollback.
- Structural, ownership, grants, RLS and rollback assertions.
- Approved contract and canonical review-request hash tests.

## Safety
- CI connects only to its ephemeral PostgreSQL service container.
- It does not connect to Supabase, Railway, WeWeb or JobOS.
- Only synthetic data and temporary role stubs are used.
- The rollback is destructive but runs only against the disposable CI database.
- Never commit production credentials, OAuth client secrets, tokens or personal data.

A successful workflow validates the migration and rollback assertions included in this harness. It does not by itself prove full FastAPI orchestration, browser execution, review concurrency or end-to-end guide publication.
