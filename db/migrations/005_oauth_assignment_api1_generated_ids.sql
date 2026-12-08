-- OAUTH ASSIGNMENT — MIGRATION 005
-- API 1: permit FastAPI-generated UUIDs for atomic investigation creation.
-- Migration 004 already grants oauth_api INSERT(id) on runs for API 10 retry.
-- This migration adds only the remaining investigations.id privilege.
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
  IF has_column_privilege('oauth_api','private.oauth_investigations','id','INSERT') THEN
    RAISE EXCEPTION 'API 1 investigation generated-ID grant already exists; inspect migration state';
  END IF;
  IF NOT has_column_privilege('oauth_api','private.oauth_investigation_runs','id','INSERT') THEN
    RAISE EXCEPTION 'API 10 run generated-ID grant is missing; apply Migration 004 first';
  END IF;
END
$preflight$;

-- FastAPI generates both UUIDs before the transaction's INSERT statements.
-- API 10 already owns the run identity grant; API 1 adds the investigation grant.
GRANT INSERT (id)
  ON private.oauth_investigations TO oauth_api;

COMMIT;
