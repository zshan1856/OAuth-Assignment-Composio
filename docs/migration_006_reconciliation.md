# Migration 006 reconciliation

**Status: superseded; do not apply independently to the shared Supabase project.**

## Decision

Migration 006 (`006_oauth_assignment_api9_review_validation.sql`) is retained in the repository as a candidate migration for the disposable PostgreSQL 17 CI database. Its header explicitly scopes it to that candidate environment.

The shared Supabase project does not record Migration 006 as applied. This is intentional and must not be “corrected” by applying the file or by inserting a synthetic row into `supabase_migrations.schema_migrations`.

## Why

Migration 007 also replaces `private.oauth_respond_to_review(uuid,uuid,text,jsonb,text,text)`. The live function includes the API 9 review-input validation introduced by Migration 006, and additionally enforces the workspace capability check introduced by Migration 007.

Applying Migration 006 after Migration 007 would replace the live function with the earlier implementation and remove that workspace capability authorization check. That would be a security regression.

## Shared Supabase migration history

The audited shared project records these OAuth migrations:

| Migration | Recorded version |
|---|---|
| 003 | `20261208005055` |
| 004 | `20261208005119` |
| 005 | `20261208005131` |
| 007 | `20261209154905` |

Migration 006 is not recorded.

## Operational requirements

- Do not apply Migration 006 to the shared Supabase project.
- Do not add a fabricated Migration 006 history row.
- Preserve the live `oauth_respond_to_review` function's API 9 validation and Migration 007 workspace capability authorization check.
- Do not use `db/rollback/006_oauth_assignment_api9_review_validation_rollback.sql` against the shared project; it restores an older function implementation and is not an appropriate reconciliation action.
- Any future change to the live function or migration history requires a separate reviewed change and explicit authorization.

## Audit scope

This note records the read-only reconciliation decision. It does not change Supabase schema, function definitions, permissions, migration history, Railway configuration, worker state, or application code.
