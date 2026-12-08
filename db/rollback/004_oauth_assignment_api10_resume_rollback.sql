-- OAUTH ASSIGNMENT — MIGRATION 004 ROLLBACK
-- Review only. Destructive to API 10 resume idempotency history.
-- Stop the API and worker before running. Export resume_requests first if needed.
-- Run only after confirming Migration 004 was applied and no active resume is queued.

BEGIN;

DO $guard$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='private' AND table_name='oauth_investigation_runs'
      AND column_name='resume_requests'
  ) THEN
    RAISE EXCEPTION 'resume_requests column is missing; inspect migration state';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_policy
    WHERE polname='oauth_runs_api_resume_update'
  ) THEN
    RAISE EXCEPTION 'API 10 resume policy is missing; inspect migration state';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE tgname='oauth_runs_resume_requests_append_guard' AND NOT tgisinternal
  ) THEN
    RAISE EXCEPTION 'API 10 resume guard trigger is missing; inspect migration state';
  END IF;
  IF to_regprocedure('private.guard_run_resume_requests_append()') IS NULL THEN
    RAISE EXCEPTION 'API 10 resume guard function is missing; inspect migration state';
  END IF;
  IF EXISTS (
    SELECT 1 FROM private.oauth_investigation_runs
    WHERE status IN ('queued','running','needs_review') AND execution_mode='resume'
  ) THEN
    RAISE EXCEPTION 'A resume is queued; stop workers and reconcile before rollback';
  END IF;
END
$guard$;

DROP TRIGGER oauth_runs_resume_requests_append_guard
  ON private.oauth_investigation_runs;
DROP POLICY oauth_runs_api_resume_update
  ON private.oauth_investigation_runs;
REVOKE INSERT (id)
  ON private.oauth_investigation_runs FROM oauth_api;
REVOKE SELECT (resume_requests)
  ON private.oauth_investigation_runs FROM oauth_api;
REVOKE UPDATE (execution_mode,status,available_at,completed_at,updated_at,resume_requests)
  ON private.oauth_investigation_runs FROM oauth_api;
DROP FUNCTION private.guard_run_resume_requests_append();
ALTER TABLE private.oauth_investigation_runs
  DROP CONSTRAINT oauth_runs_resume_requests_array_ck,
  DROP COLUMN resume_requests;

COMMIT;
