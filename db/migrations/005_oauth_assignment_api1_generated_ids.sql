-- OAUTH ASSIGNMENT — MIGRATION 005
-- API 1: permit FastAPI-generated UUIDs for atomic create/idempotency response persistence.
-- No table, function, endpoint, stage, or RLS policy is added.
BEGIN;

DO $preflight$
BEGIN
  IF to_regclass('private.oauth_investigations') IS NULL
     OR to_regclass('private.oauth_investigation_runs') IS NULL THEN
    RAISE EXCEPTION 'Migration 003 investigation/run tables are missing';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='oauth_api') THEN
    RAISE EXCEPTION 'oauth_api role is missing';
  END IF;
  IF has_column_privilege('oauth_api','private.oauth_investigations','id','INSERT')
     OR has_column_privilege('oauth_api','private.oauth_investigation_runs','id','INSERT') THEN
    RAISE EXCEPTION 'API 1 generated-ID grants already exist; inspect migration state';
  END IF;
END
$preflight$;

-- FastAPI generates both UUIDs before the transaction's INSERT statements.
-- This permits create_response_json to contain stable IDs and be persisted
-- atomically with the investigation and initial run.
GRANT INSERT (id)
  ON private.oauth_investigations TO oauth_api;
GRANT INSERT (id)
  ON private.oauth_investigation_runs TO oauth_api;

COMMIT;
