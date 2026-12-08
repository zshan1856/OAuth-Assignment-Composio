-- OAUTH ASSIGNMENT — MIGRATION 005 ROLLBACK
-- Removes only the API 1 investigation generated-ID grant.
-- The run ID grant belongs to Migration 004 and must remain until its rollback.
BEGIN;

DO $guard$
BEGIN
  IF NOT has_column_privilege('oauth_api','private.oauth_investigations','id','INSERT') THEN
    RAISE EXCEPTION 'Expected API 1 investigation generated-ID grant is missing; inspect migration state';
  END IF;
  IF NOT has_column_privilege('oauth_api','private.oauth_investigation_runs','id','INSERT') THEN
    RAISE EXCEPTION 'Expected API 10 run generated-ID grant is missing; inspect migration state';
  END IF;
END
$guard$;

REVOKE INSERT (id)
  ON private.oauth_investigations FROM oauth_api;

COMMIT;
