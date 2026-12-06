\set ON_ERROR_STOP on

-- Fixtures are created by the disposable PostgreSQL CI owner.
INSERT INTO private.oauth_applications(canonical_name,normalized_name,identity_key)
VALUES ('CI API10 Resume','ci api10 resume','ci:api10:'||gen_random_uuid())
RETURNING id AS app_id \gset

INSERT INTO private.oauth_investigations(application_id,submitted_input)
VALUES (:'app_id'::uuid,'CI API 10 retryable failed run')
RETURNING id AS investigation_id \gset

INSERT INTO private.oauth_investigation_runs(
  investigation_id,run_number,execution_mode,status,last_error,completed_at
)
VALUES (
  :'investigation_id'::uuid,1,'initial','failed',
  '{"error_code":"PROVIDER_UNAVAILABLE","retryable":true}'::jsonb,clock_timestamp()
)
RETURNING id AS run_id \gset

INSERT INTO private.oauth_applications(canonical_name,normalized_name,identity_key)
VALUES ('CI API10 Pending Review','ci api10 pending review','ci:api10-review:'||gen_random_uuid())
RETURNING id AS review_app_id \gset

INSERT INTO private.oauth_investigations(application_id,submitted_input)
VALUES (:'review_app_id'::uuid,'CI API 10 pending review run')
RETURNING id AS review_investigation_id \gset

INSERT INTO private.oauth_investigation_runs(
  investigation_id,run_number,execution_mode,status,last_error,completed_at
)
VALUES (
  :'review_investigation_id'::uuid,1,'initial','failed',
  '{"error_code":"PROVIDER_UNAVAILABLE","retryable":true}'::jsonb,clock_timestamp()
)
RETURNING id AS review_run_id \gset

INSERT INTO private.oauth_investigation_stage_runs(
  run_id,stage_name,attempt_number,review_state
)
VALUES (
  :'review_run_id'::uuid,'documentation_discovery',1,
  jsonb_build_object('reviews',jsonb_build_array(jsonb_build_object(
    'review_id',gen_random_uuid(),'status','pending'
  )))
);

INSERT INTO private.oauth_applications(canonical_name,normalized_name,identity_key)
VALUES ('CI API10 Permanent Failure','ci api10 permanent failure','ci:api10-permanent:'||gen_random_uuid())
RETURNING id AS permanent_app_id \gset

INSERT INTO private.oauth_investigations(application_id,submitted_input)
VALUES (:'permanent_app_id'::uuid,'CI API 10 permanent failed run')
RETURNING id AS permanent_investigation_id \gset

INSERT INTO private.oauth_investigation_runs(
  investigation_id,run_number,execution_mode,status,last_error,completed_at
)
VALUES (
  :'permanent_investigation_id'::uuid,1,'initial','failed',
  '{"error_code":"INVALID_INPUT","retryable":false}'::jsonb,clock_timestamp()
)
RETURNING id AS permanent_run_id \gset

-- Save fixture IDs in session settings for PL/pgSQL rejection assertions.
SELECT set_config('ci.api10_run_id', :'run_id', false);
SELECT set_config('ci.api10_investigation_id', :'investigation_id', false);
SELECT set_config('ci.api10_review_run_id', :'review_run_id', false);
SELECT set_config('ci.api10_review_investigation_id', :'review_investigation_id', false);

-- First explicit resume: same run ID, queued, and an immutable idempotency record.
SET SESSION AUTHORIZATION oauth_api;
UPDATE private.oauth_investigation_runs
SET execution_mode='resume',
    status='queued',
    available_at=clock_timestamp(),
    completed_at=NULL,
    updated_at=clock_timestamp(),
    resume_requests=resume_requests || jsonb_build_array(jsonb_build_object(
      'idempotency_key','ci-api10-resume-1',
      'request_hash',repeat('a',64),
      'response_json',jsonb_build_object(
        'investigation_id',:'investigation_id',
        'run_id',:'run_id',
        'run_number',1,
        'execution_mode','resume',
        'status','queued',
        'created_at',clock_timestamp()
      ),
      'accepted_at',clock_timestamp()
    ))
WHERE id=:'run_id'::uuid
RETURNING id,status;

RESET SESSION AUTHORIZATION;
SELECT 1/(CASE WHEN status='queued' AND execution_mode='resume'
  AND jsonb_array_length(resume_requests)=1
  AND resume_requests->0->>'idempotency_key'='ci-api10-resume-1'
  AND resume_requests->0->'response_json'->>'run_id'=id::text
  THEN 1 ELSE 0 END)
FROM private.oauth_investigation_runs WHERE id=:'run_id'::uuid;

-- Simulate a later recoverable failure and prove a second resume appends rather
-- than overwriting the first request's idempotency response.
UPDATE private.oauth_investigation_runs
SET status='failed',completed_at=clock_timestamp(),
    last_error='{"error_code":"PROVIDER_UNAVAILABLE","retryable":true}'::jsonb
WHERE id=:'run_id'::uuid;

SET SESSION AUTHORIZATION oauth_api;
UPDATE private.oauth_investigation_runs
SET execution_mode='resume',
    status='queued',
    available_at=clock_timestamp(),
    completed_at=NULL,
    updated_at=clock_timestamp(),
    resume_requests=resume_requests || jsonb_build_array(jsonb_build_object(
      'idempotency_key','ci-api10-resume-2',
      'request_hash',repeat('b',64),
      'response_json',jsonb_build_object(
        'investigation_id',:'investigation_id',
        'run_id',:'run_id',
        'run_number',1,
        'execution_mode','resume',
        'status','queued',
        'created_at',clock_timestamp()
      ),
      'accepted_at',clock_timestamp()
    ))
WHERE id=:'run_id'::uuid
RETURNING id,status;
RESET SESSION AUTHORIZATION;

SELECT 1/(CASE WHEN status='queued' AND jsonb_array_length(resume_requests)=2
  AND resume_requests->0->>'idempotency_key'='ci-api10-resume-1'
  AND resume_requests->1->>'idempotency_key'='ci-api10-resume-2'
  THEN 1 ELSE 0 END)
FROM private.oauth_investigation_runs WHERE id=:'run_id'::uuid;

-- A permanent failure is not eligible. RLS must filter it out (zero rows updated).
SET SESSION AUTHORIZATION oauth_api;
WITH attempted AS (
  UPDATE private.oauth_investigation_runs
  SET execution_mode='resume',status='queued',available_at=clock_timestamp(),
      completed_at=NULL,updated_at=clock_timestamp(),
      resume_requests=resume_requests || jsonb_build_array(jsonb_build_object(
        'idempotency_key','ci-api10-permanent',
        'request_hash',repeat('c',64),
        'response_json',jsonb_build_object(
          'investigation_id',:'permanent_investigation_id',
          'run_id',:'permanent_run_id',
          'run_number',1,'execution_mode','resume','status','queued',
          'created_at',clock_timestamp()
        ),
        'accepted_at',clock_timestamp()
      ))
  WHERE id=:'permanent_run_id'::uuid
  RETURNING 1
)
SELECT count(*) AS permanent_update_count FROM attempted \gset
RESET SESSION AUTHORIZATION;
SELECT 1/(CASE WHEN :'permanent_update_count'::integer=0 THEN 1 ELSE 0 END);

-- Pending human review must block resume even when the last error is retryable.
SET SESSION AUTHORIZATION oauth_api;
DO $pending_review$
BEGIN
  BEGIN
    UPDATE private.oauth_investigation_runs
    SET execution_mode='resume',status='queued',available_at=clock_timestamp(),
        completed_at=NULL,updated_at=clock_timestamp(),
        resume_requests=resume_requests || jsonb_build_array(jsonb_build_object(
          'idempotency_key','ci-api10-pending-review',
          'request_hash',repeat('d',64),
          'response_json',jsonb_build_object(
            'investigation_id',current_setting('ci.api10_review_investigation_id'),
            'run_id',current_setting('ci.api10_review_run_id'),
            'run_number',1,'execution_mode','resume','status','queued',
            'created_at',clock_timestamp()
          ),
          'accepted_at',clock_timestamp()
        ))
    WHERE id=current_setting('ci.api10_review_run_id')::uuid;
    RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='expected pending review rejection';
  EXCEPTION WHEN SQLSTATE 'P0001' THEN
    IF SQLERRM <> 'resume rejected: unresolved human review' THEN RAISE; END IF;
  END;
END
$pending_review$;
RESET SESSION AUTHORIZATION;

-- Missing idempotency append must not allow a status-only transition.
UPDATE private.oauth_investigation_runs
SET status='failed',completed_at=clock_timestamp(),
    last_error='{"error_code":"PROVIDER_UNAVAILABLE","retryable":true}'::jsonb
WHERE id=:'run_id'::uuid;
SET SESSION AUTHORIZATION oauth_api;
DO $missing_idempotency$
BEGIN
  BEGIN
    UPDATE private.oauth_investigation_runs
    SET execution_mode='resume',status='queued',available_at=clock_timestamp(),
        completed_at=NULL,updated_at=clock_timestamp()
    WHERE id=current_setting('ci.api10_run_id')::uuid;
    RAISE EXCEPTION USING ERRCODE='42501',MESSAGE='expected idempotency append requirement';
  EXCEPTION WHEN SQLSTATE '42501' THEN
    IF SQLERRM <> 'API run updates must append a resume request record' THEN RAISE; END IF;
  END;
END
$missing_idempotency$;
RESET SESSION AUTHORIZATION;

-- Previously accepted records cannot be edited, reordered, or removed.
SET SESSION AUTHORIZATION oauth_api;
DO $immutable_history$
BEGIN
  BEGIN
    UPDATE private.oauth_investigation_runs
    SET execution_mode='resume',status='queued',available_at=clock_timestamp(),
        completed_at=NULL,updated_at=clock_timestamp(),
        resume_requests=jsonb_set(
          resume_requests,'{0,response_json,status}','"tampered"'::jsonb
        ) || jsonb_build_array(jsonb_build_object(
          'idempotency_key','ci-api10-resume-3',
          'request_hash',repeat('e',64),
          'response_json',jsonb_build_object(
            'investigation_id',current_setting('ci.api10_investigation_id'),
            'run_id',current_setting('ci.api10_run_id'),
            'run_number',1,'execution_mode','resume','status','queued',
            'created_at',clock_timestamp()
          ),
          'accepted_at',clock_timestamp()
        ))
    WHERE id=current_setting('ci.api10_run_id')::uuid;
    RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='expected immutable history rejection';
  EXCEPTION WHEN SQLSTATE 'P0001' THEN
    IF SQLERRM <> 'existing resume request records are immutable' THEN RAISE; END IF;
  END;
END
$immutable_history$;
RESET SESSION AUTHORIZATION;

-- Duplicate idempotency keys must be replayed by FastAPI, never appended twice.
SET SESSION AUTHORIZATION oauth_api;
DO $duplicate_key$
BEGIN
  BEGIN
    UPDATE private.oauth_investigation_runs
    SET execution_mode='resume',status='queued',available_at=clock_timestamp(),
        completed_at=NULL,updated_at=clock_timestamp(),
        resume_requests=resume_requests || jsonb_build_array(jsonb_build_object(
          'idempotency_key','ci-api10-resume-1',
          'request_hash',repeat('f',64),
          'response_json',jsonb_build_object(
            'investigation_id',current_setting('ci.api10_investigation_id'),
            'run_id',current_setting('ci.api10_run_id'),
            'run_number',1,'execution_mode','resume','status','queued',
            'created_at',clock_timestamp()
          ),
          'accepted_at',clock_timestamp()
        ))
    WHERE id=current_setting('ci.api10_run_id')::uuid;
    RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='expected duplicate key rejection';
  EXCEPTION WHEN SQLSTATE 'P0001' THEN
    IF SQLERRM <> 'resume idempotency key already exists; replay the stored response' THEN RAISE; END IF;
  END;
END
$duplicate_key$;
RESET SESSION AUTHORIZATION;

-- An older failed run must not be resumed when a newer run exists.
INSERT INTO private.oauth_applications(canonical_name,normalized_name,identity_key)
VALUES ('CI API10 Stale Run','ci api10 stale run','ci:api10-stale:'||gen_random_uuid())
RETURNING id AS stale_app_id \gset

INSERT INTO private.oauth_investigations(application_id,submitted_input)
VALUES (:'stale_app_id'::uuid,'CI API 10 stale failed run')
RETURNING id AS stale_investigation_id \gset

INSERT INTO private.oauth_investigation_runs(
  investigation_id,run_number,execution_mode,status,last_error,completed_at
)
VALUES (
  :'stale_investigation_id'::uuid,1,'initial','failed',
  '{"error_code":"PROVIDER_UNAVAILABLE","retryable":true}'::jsonb,clock_timestamp()
)
RETURNING id AS stale_run_id \gset

INSERT INTO private.oauth_investigation_runs(
  investigation_id,run_number,execution_mode,status,completed_at
)
VALUES (:'stale_investigation_id'::uuid,2,'retry','completed',clock_timestamp());

SELECT set_config('ci.api10_stale_run_id', :'stale_run_id', false);
SELECT set_config('ci.api10_stale_investigation_id', :'stale_investigation_id', false);

SET SESSION AUTHORIZATION oauth_api;
DO $stale_run$
BEGIN
  BEGIN
    UPDATE private.oauth_investigation_runs
    SET execution_mode='resume',status='queued',available_at=clock_timestamp(),
        completed_at=NULL,updated_at=clock_timestamp(),
        resume_requests=resume_requests || jsonb_build_array(jsonb_build_object(
          'idempotency_key','ci-api10-stale-run',
          'request_hash',repeat('9',64),
          'response_json',jsonb_build_object(
            'investigation_id',current_setting('ci.api10_stale_investigation_id'),
            'run_id',current_setting('ci.api10_stale_run_id'),
            'run_number',1,'execution_mode','resume','status','queued',
            'created_at',clock_timestamp()
          ),
          'accepted_at',clock_timestamp()
        ))
    WHERE id=current_setting('ci.api10_stale_run_id')::uuid;
    RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='expected stale run rejection';
  EXCEPTION WHEN SQLSTATE 'P0001' THEN
    IF SQLERRM <> 'resume rejected: run is not the latest investigation run' THEN RAISE; END IF;
  END;
END
$stale_run$;
RESET SESSION AUTHORIZATION;

SELECT 'API 10 resume smoke tests passed' AS result;
