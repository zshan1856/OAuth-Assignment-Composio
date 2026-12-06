\set ON_ERROR_STOP on

-- API 1 create path: API supplies UUIDs and stores the immutable creation response.
SELECT gen_random_uuid() AS investigation_id \gset
SELECT gen_random_uuid() AS run_id \gset
SELECT gen_random_uuid() AS trace_id \gset
SELECT clock_timestamp() AS created_at \gset

SELECT set_config('ci.investigation_id', :'investigation_id', false);
SET SESSION AUTHORIZATION oauth_api;

INSERT INTO private.oauth_investigations(
  id,application_id,submitted_input,submitted_url,scenario_input,
  create_idempotency_key,create_request_hash,create_response_json
) VALUES (
  :'investigation_id'::uuid,NULL,'Notion','https://www.notion.so',
  '{"scenario_description":"Connect Notion to an internal CRM"}'::jsonb,
  'ci-api1-create-key-001',repeat('a',64),
  jsonb_build_object(
    'investigation_id',:'investigation_id',
    'application_id',NULL,
    'run_id',:'run_id',
    'trace_id',:'trace_id',
    'investigation_status','queued',
    'run_number',1,
    'created_at',:'created_at'
  )
);

INSERT INTO private.oauth_investigation_runs(
  id,investigation_id,run_number,execution_mode,status,available_at,
  idempotency_key,request_hash,response_json
) VALUES (
  :'run_id'::uuid,:'investigation_id'::uuid,1,'initial','queued',clock_timestamp(),
  'ci-api1-run-key-001',repeat('b',64),
  jsonb_build_object(
    'investigation_id',:'investigation_id',
    'application_id',NULL,
    'run_id',:'run_id',
    'trace_id',:'trace_id',
    'investigation_status','queued',
    'run_number',1,
    'created_at',:'created_at'
  )
);

-- The original response remains a creation-time snapshot with application_id null.
SELECT 1/(CASE WHEN create_response_json->'application_id'='null'::jsonb
  AND create_response_json->>'investigation_id'=:'investigation_id'
  AND create_response_json->>'run_id'=:'run_id'
  THEN 1 ELSE 0 END)
FROM private.oauth_investigations WHERE id=:'investigation_id'::uuid;

-- API must not be able to create canonical applications.
DO $api_app_insert_denied$
BEGIN
  BEGIN
    INSERT INTO private.oauth_applications(canonical_name,normalized_name,identity_key)
    VALUES ('Forbidden API App','forbidden api app','ci:forbidden-api-app');
    RAISE EXCEPTION 'API unexpectedly inserted canonical application';
  EXCEPTION WHEN insufficient_privilege THEN
    NULL;
  END;
END
$api_app_insert_denied$;

-- API must not be able to set application_id directly.
DO $api_link_denied$
BEGIN
  BEGIN
    UPDATE private.oauth_investigations
      SET application_id=gen_random_uuid()
      WHERE id=current_setting('ci.investigation_id')::uuid;
    RAISE EXCEPTION 'API unexpectedly updated investigation application_id';
  EXCEPTION WHEN insufficient_privilege THEN
    NULL;
  END;
END
$api_link_denied$;

RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION oauth_worker;

-- Worker claims the queued run; application writes are fenced to this live lease.
SELECT run_id,lease_generation,lease_capability
FROM private.oauth_claim_next_run('ci-api1-worker',60) \\gset claim_
SELECT set_config('oauth.run_id', :'claim_run_id', false);
SELECT set_config('oauth.worker_id', 'ci-api1-worker', false);
SELECT set_config('oauth.lease_generation', :'claim_lease_generation', false);
SELECT set_config('oauth.lease_capability', :'claim_lease_capability', false);

-- Worker creates the canonical record and links it after the investigation has a run.
INSERT INTO private.oauth_applications(canonical_name,normalized_name,identity_key,canonical_domain,website_url)
VALUES ('Notion','notion','domain:notion.so','notion.so','https://www.notion.so')
RETURNING id AS application_id \gset

UPDATE private.oauth_investigations
SET application_id=:'application_id'::uuid,updated_at=clock_timestamp()
WHERE id=:'investigation_id'::uuid;

SELECT 1/(CASE WHEN application_id=:'application_id'::uuid THEN 1 ELSE 0 END)
FROM private.oauth_investigations WHERE id=:'investigation_id'::uuid;

-- Unique identity_key is the final duplicate-insert guard.
DO $duplicate_identity$
BEGIN
  BEGIN
    INSERT INTO private.oauth_applications(canonical_name,normalized_name,identity_key)
    VALUES ('Notion duplicate','notion','domain:notion.so');
    RAISE EXCEPTION 'duplicate canonical identity unexpectedly inserted';
  EXCEPTION WHEN unique_violation THEN
    NULL;
  END;
END
$duplicate_identity$;

RESET SESSION AUTHORIZATION;
SELECT 'API 1 application identity smoke tests passed' AS result;
