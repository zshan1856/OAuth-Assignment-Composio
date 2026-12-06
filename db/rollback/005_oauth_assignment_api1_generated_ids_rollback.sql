-- OAUTH ASSIGNMENT — MIGRATION 005 ROLLBACK
-- Removes only the two API 1 generated-ID column grants.
BEGIN;

DO $guard$
BEGIN
  IF NOT has_column_privilege('oauth_api','private.oauth_investigations','id','INSERT')
     OR NOT has_column_privilege('oauth_api','private.oauth_investigation_runs','id','INSERT') THEN
    RAISE EXCEPTION 'Expected API 1 generated-ID grants are not both present; inspect migration state';
  END IF;
END
$guard$;

REVOKE INSERT (id)
  ON private.oauth_investigations FROM oauth_api;
REVOKE INSERT (id)
  ON private.oauth_investigation_runs FROM oauth_api;

COMMIT;
