-- OAUTH ASSIGNMENT — MIGRATION 003 ROLLBACK
-- REVIEW ONLY. Never run automatically as a migration failure handler.
-- Destructive: removes the nine OAuth tables and five OAuth functions created
-- by Migration 003, plus the three OAuth-only roles.
-- Does not touch non-oauth objects, existing JobOS tables, grants, policies,
-- schema private, schema extensions, or pgcrypto.
--
-- Preconditions:
--   * Confirm Migration 003 was applied to the intended project.
--   * Stop OAuth API and worker services.
--   * Export any OAuth data/evidence/guide versions that must be retained.
--   * Confirm no later migration depends on these objects.
--   * Revoke/remove external role credentials separately if provisioned.
--
-- This rollback is intentionally explicit and scoped. It drops data.

BEGIN;

DO $guard$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='oauth_function_owner')
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='oauth_api')
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='oauth_worker') THEN
    RAISE EXCEPTION 'Expected Migration 003 roles not all present; inspect state and reconcile manually';
  END IF;
  IF (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
      WHERE n.nspname='private' AND c.relkind='r' AND c.relname LIKE 'oauth_%') <> 9 THEN
    RAISE EXCEPTION 'Expected exactly nine OAuth tables; inspect state and reconcile manually';
  END IF;
  IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
      WHERE n.nspname='private' AND p.proname IN ('oauth_claim_next_run','oauth_renew_run_lease',
        'oauth_append_event','oauth_publish_guide','oauth_respond_to_review')) <> 5 THEN
    RAISE EXCEPTION 'Expected exactly five OAuth functions; inspect state and reconcile manually';
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname='private' AND c.relkind IN ('r','p','v','m','S','f')
      AND c.relname LIKE 'oauth_%'
      AND c.relname NOT IN (
        'oauth_applications','oauth_investigations','oauth_investigation_runs',
        'oauth_investigation_stage_runs','oauth_investigation_events',
        'oauth_guide_sources','oauth_evidence_claims','oauth_test_runs','oauth_guide_versions',
        'oauth_investigation_run_review_state'
      )
  ) THEN
    RAISE EXCEPTION 'Additional oauth_ objects exist; rollback would be incomplete. Stop and inspect.';
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='private' AND p.proname LIKE 'oauth_%'
      AND p.proname NOT IN ('oauth_claim_next_run','oauth_renew_run_lease','oauth_append_event',
        'oauth_publish_guide','oauth_respond_to_review')
  ) THEN
    RAISE EXCEPTION 'Additional OAuth functions exist; rollback would be incomplete. Stop and inspect.';
  END IF;
END
$guard$;

DROP FUNCTION IF EXISTS private.oauth_respond_to_review(uuid,uuid,text,jsonb,text,text);
DROP FUNCTION IF EXISTS private.oauth_publish_guide(uuid,uuid,jsonb,text,text,bigint,text);
DROP FUNCTION IF EXISTS private.oauth_append_event(jsonb,text,bigint,text);
DROP FUNCTION IF EXISTS private.oauth_renew_run_lease(uuid,text,bigint,text,integer);
DROP FUNCTION IF EXISTS private.oauth_claim_next_run(text,integer);

DROP VIEW IF EXISTS private.oauth_investigation_run_review_state;
-- Remove cross-table RLS policies before dropping their referenced run table.
DROP POLICY IF EXISTS oauth_investigations_worker_fenced ON private.oauth_investigations;
DROP POLICY IF EXISTS oauth_apps_worker_fenced ON private.oauth_applications;
DROP TABLE IF EXISTS private.oauth_guide_versions;
DROP TABLE IF EXISTS private.oauth_evidence_claims;
DROP TABLE IF EXISTS private.oauth_test_runs;
DROP TABLE IF EXISTS private.oauth_guide_sources;
DROP TABLE IF EXISTS private.oauth_investigation_events;
DROP TABLE IF EXISTS private.oauth_investigation_stage_runs;
DROP TABLE IF EXISTS private.oauth_investigation_runs;
DROP TABLE IF EXISTS private.oauth_investigations;
DROP TABLE IF EXISTS private.oauth_applications;

-- Roles must be unowned and have no external dependencies before this point.
REVOKE CREATE ON SCHEMA private FROM oauth_function_owner;
REVOKE USAGE ON SCHEMA private FROM oauth_api,oauth_worker,oauth_function_owner;
REVOKE USAGE ON SCHEMA extensions FROM oauth_worker,oauth_function_owner;
REVOKE EXECUTE ON FUNCTION extensions.digest(bytea,text) FROM oauth_worker,oauth_function_owner;
REVOKE EXECUTE ON FUNCTION extensions.gen_random_bytes(integer) FROM oauth_function_owner;
REVOKE oauth_function_owner FROM CURRENT_USER;

DROP ROLE oauth_api;
DROP ROLE oauth_worker;
DROP ROLE oauth_function_owner;

COMMIT;
