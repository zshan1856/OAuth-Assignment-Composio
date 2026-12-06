-- OAUTH ASSIGNMENT — MIGRATION 004
-- API 10 explicit same-run resume capability.
-- Additive and narrowly scoped: no new tables, columns, functions, or endpoints.
-- Applies after Migration 003. Review and validate in disposable PostgreSQL first.

BEGIN;

DO $preflight$
BEGIN
  IF to_regclass('private.oauth_investigation_runs') IS NULL
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='oauth_api') THEN
    RAISE EXCEPTION 'Migration 003 run table or oauth_api role is missing';
  END IF;
  IF NOT (SELECT c.relrowsecurity
          FROM pg_class c
          WHERE c.oid='private.oauth_investigation_runs'::regclass) THEN
    RAISE EXCEPTION 'RLS must be enabled on oauth_investigation_runs';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_policies
    WHERE schemaname='private' AND tablename='oauth_investigation_runs'
      AND policyname='oauth_runs_api_read' AND cmd='SELECT'
  ) THEN
    RAISE EXCEPTION 'Expected API run SELECT policy is missing';
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_policies
    WHERE schemaname='private' AND tablename='oauth_investigation_runs'
      AND policyname='oauth_runs_api_resume'
  ) THEN
    RAISE EXCEPTION 'API resume policy already exists; inspect before applying';
  END IF;
  IF has_table_privilege('oauth_api','private.oauth_investigation_runs','UPDATE') THEN
    RAISE EXCEPTION 'oauth_api unexpectedly has table-level UPDATE; reconcile before applying';
  END IF;
END
$preflight$;

-- Explicitly remove any prior column-level grant before granting the exact allowlist.
REVOKE UPDATE ON TABLE private.oauth_investigation_runs FROM oauth_api;
REVOKE UPDATE (
  execution_mode,status,available_at,idempotency_key,request_hash,response_json,
  completed_at,updated_at
) ON TABLE private.oauth_investigation_runs FROM oauth_api;

GRANT UPDATE (
  execution_mode,status,available_at,idempotency_key,request_hash,response_json,
  completed_at,updated_at
) ON TABLE private.oauth_investigation_runs TO oauth_api;

-- An API caller can transition only a terminal, retryable failed run with no
-- unresolved investigation-level or stage-level review into a queued resume.
-- The existing API SELECT policy is also required for UPDATE under PostgreSQL RLS.
CREATE POLICY oauth_runs_api_resume
ON private.oauth_investigation_runs
FOR UPDATE
TO oauth_api
USING (
  status='failed'
  AND completed_at IS NOT NULL
  AND worker_id IS NULL
  AND lease_expires_at IS NULL
  AND heartbeat_at IS NULL
  AND jsonb_typeof(last_error)='object'
  AND last_error->>'retryable'='true'
  AND NOT EXISTS (
    SELECT 1
    FROM private.oauth_investigation_run_review_state rv
    CROSS JOIN LATERAL jsonb_array_elements(
      CASE WHEN jsonb_typeof(rv.review_state->'reviews')='array'
           THEN rv.review_state->'reviews' ELSE '[]'::jsonb END
    ) review_item
    WHERE rv.run_id=oauth_investigation_runs.id
      AND review_item->>'status'='pending'
  )
  AND NOT EXISTS (
    SELECT 1
    FROM private.oauth_investigation_stage_runs sr
    CROSS JOIN LATERAL jsonb_array_elements(
      CASE WHEN jsonb_typeof(sr.review_state->'reviews')='array'
           THEN sr.review_state->'reviews' ELSE '[]'::jsonb END
    ) review_item
    WHERE sr.run_id=oauth_investigation_runs.id
      AND review_item->>'status'='pending'
  )
)
WITH CHECK (
  status='queued'
  AND execution_mode='resume'
  AND available_at<=clock_timestamp()
  AND worker_id IS NULL
  AND lease_expires_at IS NULL
  AND heartbeat_at IS NULL
  AND completed_at IS NULL
  AND idempotency_key IS NOT NULL
  AND length(btrim(idempotency_key))>0
  AND request_hash ~ '^[0-9a-f]{64}$'
  AND jsonb_typeof(response_json)='object'
);

COMMIT;

-- Post-migration verification (run separately):
-- SELECT has_column_privilege('oauth_api','private.oauth_investigation_runs','status','UPDATE');
-- SELECT has_column_privilege('oauth_api','private.oauth_investigation_runs','worker_id','UPDATE');
-- SELECT * FROM pg_policies
-- WHERE schemaname='private' AND tablename='oauth_investigation_runs'
--   AND policyname='oauth_runs_api_resume';
