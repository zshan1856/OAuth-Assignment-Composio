-- OAUTH ASSIGNMENT — MIGRATION 004
-- API 10 explicit same-run resume support.
-- Adds durable per-resume idempotency history to the existing run table.
-- Does not add tables, public endpoints, or callable oauth_* runtime functions.
-- One internal trigger function enforces append-only resume request history.
-- Apply only after Migration 003 and its validation have succeeded.

BEGIN;

DO $preflight$
BEGIN
  IF to_regclass('private.oauth_investigation_runs') IS NULL
     OR to_regclass('private.oauth_investigation_stage_runs') IS NULL
     OR to_regclass('private.oauth_investigation_run_review_state') IS NULL THEN
    RAISE EXCEPTION 'Migration 003 run, stage-run, or review-state objects are missing';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='oauth_api')
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='oauth_worker') THEN
    RAISE EXCEPTION 'Migration 003 API/worker roles are missing';
  END IF;
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='private' AND table_name='oauth_investigation_runs'
      AND column_name='resume_requests'
  ) THEN
    RAISE EXCEPTION 'resume_requests already exists; inspect migration state';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_policy WHERE polname='oauth_runs_api_resume_update') THEN
    RAISE EXCEPTION 'API 10 resume policy already exists; inspect migration state';
  END IF;
  IF to_regprocedure('private.guard_run_resume_requests_append()') IS NOT NULL THEN
    RAISE EXCEPTION 'Resume guard function already exists; inspect migration state';
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE tgname='oauth_runs_resume_requests_append_guard'
      AND NOT tgisinternal
  ) THEN
    RAISE EXCEPTION 'Resume guard trigger already exists; inspect migration state';
  END IF;
END
$preflight$;

ALTER TABLE private.oauth_investigation_runs
  ADD COLUMN resume_requests jsonb NOT NULL DEFAULT '[]'::jsonb,
  ADD CONSTRAINT oauth_runs_resume_requests_array_ck
    CHECK (jsonb_typeof(resume_requests)='array');

-- The API may inspect its own resume history for idempotent replay, but receives
-- no access to worker identity, lease capability, or protected run metadata.
GRANT SELECT (resume_requests)
  ON private.oauth_investigation_runs TO oauth_api;

-- API 10 may update only the fields required to queue an eligible failed run.
-- Worker-owned lease/claim fields, run identity, event sequence, error and metadata
-- remain unavailable for direct API updates.
GRANT UPDATE (execution_mode,status,available_at,completed_at,updated_at,resume_requests)
  ON private.oauth_investigation_runs TO oauth_api;

CREATE POLICY oauth_runs_api_resume_update
  ON private.oauth_investigation_runs
  FOR UPDATE TO oauth_api
  USING (
    status='failed'
    AND completed_at IS NOT NULL
    AND worker_id IS NULL
    AND lease_expires_at IS NULL
    AND heartbeat_at IS NULL
    AND jsonb_typeof(last_error->'retryable')='boolean'
    AND last_error->'retryable'='true'::jsonb
  )
  WITH CHECK (
    status='queued'
    AND execution_mode='resume'
    AND available_at<=clock_timestamp()
    AND worker_id IS NULL
    AND lease_expires_at IS NULL
    AND heartbeat_at IS NULL
    AND completed_at IS NULL
  );

-- Internal trigger guard. This is not a public RPC and is not callable by API
-- clients. The five existing oauth_* runtime functions remain unchanged.
CREATE FUNCTION private.guard_run_resume_requests_append()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, private
AS $fn$
DECLARE
  v_old_count integer;
  v_new_count integer;
  v_entry jsonb;
  v_i integer;
  v_key text;
BEGIN
  IF session_user <> 'oauth_api' THEN
    IF NEW.resume_requests IS DISTINCT FROM OLD.resume_requests THEN
      RAISE EXCEPTION USING ERRCODE='42501',
        MESSAGE='only oauth_api may append API 10 resume request records';
    END IF;
    RETURN NEW;
  END IF;

  -- Every direct oauth_api UPDATE on this table must be a single, audited resume
  -- transition. This also prevents changing status without recording idempotency.
  IF NEW.resume_requests IS NOT DISTINCT FROM OLD.resume_requests THEN
    RAISE EXCEPTION USING ERRCODE='42501',
      MESSAGE='API run updates must append a resume request record';
  END IF;

  IF OLD.status <> 'failed' OR OLD.completed_at IS NULL
     OR NEW.status <> 'queued'
     OR NEW.execution_mode <> 'resume'
     OR NEW.completed_at IS NOT NULL
     OR NEW.worker_id IS NOT NULL
     OR NEW.lease_expires_at IS NOT NULL
     OR NEW.heartbeat_at IS NOT NULL
     OR NEW.lease_generation <> OLD.lease_generation THEN
    RAISE EXCEPTION USING ERRCODE='P0001',
      MESSAGE='resume rejected: invalid run state transition';
  END IF;

  IF jsonb_typeof(OLD.last_error) IS DISTINCT FROM 'object'
     OR jsonb_typeof(OLD.last_error->'retryable') IS DISTINCT FROM 'boolean'
     OR OLD.last_error->'retryable' IS DISTINCT FROM 'true'::jsonb THEN
    RAISE EXCEPTION USING ERRCODE='P0001',
      MESSAGE='resume rejected: failure is not classified as retryable';
  END IF;

  -- Explicit resume applies only to the latest run for the investigation.
  IF OLD.run_number IS DISTINCT FROM (
    SELECT max(r.run_number)
    FROM private.oauth_investigation_runs r
    WHERE r.investigation_id=OLD.investigation_id
  ) THEN
    RAISE EXCEPTION USING ERRCODE='P0001',
      MESSAGE='resume rejected: run is not the latest investigation run';
  END IF;

  -- A failed run must not be resumed while any investigation- or stage-level
  -- human review remains pending. Review state is read through approved surfaces.
  IF EXISTS (
    SELECT 1
    FROM private.oauth_investigation_stage_runs s
    CROSS JOIN LATERAL jsonb_array_elements(
      CASE WHEN jsonb_typeof(s.review_state->'reviews')='array'
        THEN s.review_state->'reviews' ELSE '[]'::jsonb END
    ) review_item
    WHERE s.run_id=OLD.id AND review_item->>'status'='pending'
  ) OR EXISTS (
    SELECT 1
    FROM private.oauth_investigation_run_review_state rs
    CROSS JOIN LATERAL jsonb_array_elements(
      CASE WHEN jsonb_typeof(rs.review_state->'reviews')='array'
        THEN rs.review_state->'reviews' ELSE '[]'::jsonb END
    ) review_item
    WHERE rs.run_id=OLD.id AND review_item->>'status'='pending'
  ) THEN
    RAISE EXCEPTION USING ERRCODE='P0001',
      MESSAGE='resume rejected: unresolved human review';
  END IF;

  -- Defence in depth: even if column grants are accidentally widened later,
  -- the API cannot mutate worker-owned fields, identifiers, history, or metadata.
  IF ROW(
    NEW.id,NEW.investigation_id,NEW.run_number,NEW.attempt_count,NEW.claim_count,
    NEW.worker_id,NEW.lease_expires_at,NEW.heartbeat_at,NEW.lease_generation,
    NEW.last_event_sequence,NEW.idempotency_key,NEW.request_hash,NEW.response_json,
    NEW.started_at,NEW.last_error,NEW.metadata,NEW.created_at
  ) IS DISTINCT FROM ROW(
    OLD.id,OLD.investigation_id,OLD.run_number,OLD.attempt_count,OLD.claim_count,
    OLD.worker_id,OLD.lease_expires_at,OLD.heartbeat_at,OLD.lease_generation,
    OLD.last_event_sequence,OLD.idempotency_key,OLD.request_hash,OLD.response_json,
    OLD.started_at,OLD.last_error,OLD.metadata,OLD.created_at
  ) THEN
    RAISE EXCEPTION USING ERRCODE='42501',
      MESSAGE='API resume attempted to modify protected run fields';
  END IF;

  IF NEW.updated_at < OLD.updated_at OR NEW.available_at > clock_timestamp() + interval '5 minutes' THEN
    RAISE EXCEPTION USING ERRCODE='22023',
      MESSAGE='resume timestamps are invalid';
  END IF;

  IF jsonb_typeof(OLD.resume_requests) IS DISTINCT FROM 'array'
     OR jsonb_typeof(NEW.resume_requests) IS DISTINCT FROM 'array' THEN
    RAISE EXCEPTION USING ERRCODE='22023',
      MESSAGE='resume_requests must remain a JSON array';
  END IF;

  v_old_count := jsonb_array_length(OLD.resume_requests);
  v_new_count := jsonb_array_length(NEW.resume_requests);
  IF v_new_count <> v_old_count + 1 THEN
    RAISE EXCEPTION USING ERRCODE='P0001',
      MESSAGE='resume request history is append-only; exactly one record must be added';
  END IF;

  IF v_old_count > 0 THEN
    FOR v_i IN 0..v_old_count-1 LOOP
      IF NEW.resume_requests->v_i IS DISTINCT FROM OLD.resume_requests->v_i THEN
        RAISE EXCEPTION USING ERRCODE='P0001',
          MESSAGE='existing resume request records are immutable';
      END IF;
    END LOOP;
  END IF;

  v_entry := NEW.resume_requests->v_old_count;
  IF jsonb_typeof(v_entry) IS DISTINCT FROM 'object' THEN
    RAISE EXCEPTION USING ERRCODE='22023',
      MESSAGE='resume request record must be a JSON object';
  END IF;
  IF (SELECT count(*) FROM jsonb_object_keys(v_entry)) <> 4
     OR NOT (v_entry ?& ARRAY['idempotency_key','request_hash','response_json','accepted_at'])
     OR jsonb_typeof(v_entry->'idempotency_key') IS DISTINCT FROM 'string'
     OR length(btrim(v_entry->>'idempotency_key')) NOT BETWEEN 1 AND 255
     OR jsonb_typeof(v_entry->'request_hash') IS DISTINCT FROM 'string'
     OR (v_entry->>'request_hash') !~ '^[0-9a-f]{64}
  v_key := v_entry->>'idempotency_key';
  IF EXISTS (
    SELECT 1
    FROM jsonb_array_elements(OLD.resume_requests) prior
    WHERE prior->>'idempotency_key'=v_key
  ) OR EXISTS (
    SELECT 1
    FROM private.oauth_investigation_runs prior_run
    WHERE prior_run.investigation_id=OLD.investigation_id
      AND prior_run.id<>OLD.id
      AND prior_run.idempotency_key=v_key
  ) OR EXISTS (
    SELECT 1
    FROM private.oauth_investigation_runs prior_run
    CROSS JOIN LATERAL jsonb_array_elements(
      CASE WHEN jsonb_typeof(prior_run.resume_requests)='array'
        THEN prior_run.resume_requests ELSE '[]'::jsonb END
    ) prior_request
    WHERE prior_run.investigation_id=OLD.investigation_id
      AND prior_request->>'idempotency_key'=v_key
  ) THEN
    RAISE EXCEPTION USING ERRCODE='P0001',
      MESSAGE='resume idempotency key already exists; replay the stored response';
  END IF;

  IF jsonb_typeof(v_entry->'response_json') IS DISTINCT FROM 'object' THEN
    RAISE EXCEPTION USING ERRCODE='22023',
      MESSAGE='stored resume response must be a JSON object';
  END IF;
  IF (SELECT count(*) FROM jsonb_object_keys(v_entry->'response_json')) <> 6
     OR NOT (v_entry->'response_json' ?& ARRAY[
       'investigation_id','run_id','run_number','execution_mode','status','created_at'
     ])
     OR (v_entry->'response_json'->>'investigation_id') IS DISTINCT FROM OLD.investigation_id::text
     OR (v_entry->'response_json'->>'run_id') IS DISTINCT FROM OLD.id::text
     OR (v_entry->'response_json'->>'run_number') IS DISTINCT FROM OLD.run_number::text
     OR (v_entry->'response_json'->>'execution_mode') IS DISTINCT FROM 'resume'
     OR (v_entry->'response_json'->>'status') IS DISTINCT FROM 'queued'
     OR jsonb_typeof(v_entry->'response_json'->'created_at') IS DISTINCT FROM 'string' THEN
    RAISE EXCEPTION USING ERRCODE='22023',
      MESSAGE='stored resume response does not match the frozen API 10 response';
  END IF;

  BEGIN
    PERFORM (v_entry->>'accepted_at')::timestamptz;
  EXCEPTION WHEN others THEN
    RAISE EXCEPTION USING ERRCODE='22023',
      MESSAGE='resume accepted_at must be a valid timestamp';
  END;

  RETURN NEW;
END
$fn$;

REVOKE ALL ON FUNCTION private.guard_run_resume_requests_append()
  FROM PUBLIC,anon,authenticated,service_role,oauth_api,oauth_worker;

CREATE TRIGGER oauth_runs_resume_requests_append_guard
  BEFORE UPDATE ON private.oauth_investigation_runs
  FOR EACH ROW
  EXECUTE FUNCTION private.guard_run_resume_requests_append();

COMMIT;

     OR jsonb_typeof(v_entry->'response_json') IS DISTINCT FROM 'object'
     OR jsonb_typeof(v_entry->'accepted_at') IS DISTINCT FROM 'string' THEN
    RAISE EXCEPTION USING ERRCODE='22023',
      MESSAGE='resume request record violates the API 10 idempotency contract';
  END IF;

  v_key := v_entry->>'idempotency_key';
  IF EXISTS (
    SELECT 1
    FROM jsonb_array_elements(OLD.resume_requests) prior
    WHERE prior->>'idempotency_key'=v_key
  ) THEN
    RAISE EXCEPTION USING ERRCODE='P0001',
      MESSAGE='resume idempotency key already exists; replay the stored response';
  END IF;

  IF (v_entry->'response_json'->>'investigation_id') IS DISTINCT FROM OLD.investigation_id::text
     OR (v_entry->'response_json'->>'run_id') IS DISTINCT FROM OLD.id::text
     OR (v_entry->'response_json'->>'run_number') IS DISTINCT FROM OLD.run_number::text
     OR (v_entry->'response_json'->>'execution_mode') IS DISTINCT FROM 'resume'
     OR (v_entry->'response_json'->>'status') IS DISTINCT FROM 'queued'
     OR jsonb_typeof(v_entry->'response_json'->'created_at') IS DISTINCT FROM 'string' THEN
    RAISE EXCEPTION USING ERRCODE='22023',
      MESSAGE='stored resume response does not match the resumed run';
  END IF;

  BEGIN
    PERFORM (v_entry->>'accepted_at')::timestamptz;
  EXCEPTION WHEN others THEN
    RAISE EXCEPTION USING ERRCODE='22023',
      MESSAGE='resume accepted_at must be a valid timestamp';
  END;

  RETURN NEW;
END
$fn$;

REVOKE ALL ON FUNCTION private.guard_run_resume_requests_append()
  FROM PUBLIC,anon,authenticated,service_role,oauth_api,oauth_worker;

CREATE TRIGGER oauth_runs_resume_requests_append_guard
  BEFORE UPDATE ON private.oauth_investigation_runs
  FOR EACH ROW
  EXECUTE FUNCTION private.guard_run_resume_requests_append();

COMMIT;
