# OAuth Assignment — Composio

Private repository for the OAuth Assignment implementation and validation work.

## Current status

**Phase 1I.6.1.4 core isolated PostgreSQL 17 validation: PASSED.**

- Approved Phase 1I.6.1.3 Migration 003 applied on PostgreSQL 17.11.
- Schema, role ownership, grants and RLS assertions passed.
- Focused runtime smoke tests passed for worker lease claim/renewal, event append/replay, JSONB guide publication, investigation-level review completion and worker re-claim.
- 7/7 Python contract/canonicalization tests passed.
- Explicit rollback and post-rollback assertions passed.

See [the validation report](docs/phase1i6_1_4_validation.md) and [the successful GitHub Actions run](https://github.com/zshan1856/OAuth-Assignment-Composio/actions/runs/47667714234).

## Repository layout

- `db/migrations/` — approved Migration 003 candidate.
- `db/rollback/` — matching explicit rollback candidate.
- `tests/sql/` — disposable database bootstrap, schema assertions, runtime smoke tests and rollback assertions.
- `tests/` — Python contract/canonicalization tests.
- `.github/workflows/` — PostgreSQL 17 CI workflow.
- `docs/` — validation reports and scope notes.

## Safety boundaries

- GitHub Actions runs against an ephemeral PostgreSQL 17 service container.
- It does not connect to Supabase, Railway, WeWeb or JobOS.
- The rollback is destructive but runs only against the disposable CI database.
- Use synthetic data only. Never commit production credentials, OAuth client secrets, access tokens, refresh tokens or personal data.

## Remaining validation

The successful migration/runtime smoke suite does not yet cover concurrent worker claims, concurrent review responses, the full 38-event valid/invalid matrix, all lease-fencing attack cases, repository transaction atomicity or end-to-end FastAPI/worker/browser/WeWeb integration. These are the remaining focused Phase 1 close-out items; the frozen database architecture remains unchanged.
