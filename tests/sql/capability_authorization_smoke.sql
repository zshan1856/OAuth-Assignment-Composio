\set ON_ERROR_STOP on
BEGIN;

-- Two synthetic anonymous workspaces and one published guide.
INSERT INTO private.oauth_investigations (
  id, submitted_input, scenario_input, workspace_token_hash, guide_share_token_hash
) VALUES
  ('10000000-0000-0000-0000-000000000001','Workspace A','{}'::jsonb,decode(repeat('11',32),'hex'),decode(repeat('aa',32),'hex')),
  ('20000000-0000-0000-0000-000000000002','Workspace B','{}'::jsonb,decode(repeat('22',32),'hex'),decode(repeat('bb',32),'hex'));

INSERT INTO private.oauth_investigation_runs (
  id, investigation_id, run_number, execution_mode, status
) VALUES
  ('10000000-0000-0000-0000-000000000011','10000000-0000-0000-0000-000000000001',1,'initial','completed'),
  ('20000000-0000-0000-0000-000000000022','20000000-0000-0000-0000-000000000002',1,'initial','completed');

INSERT INTO private.oauth_investigation_stage_runs (
  id, run_id, stage_name, attempt_number, status, input_json, output_json, completed_at
) VALUES (
  '10000000-0000-0000-0000-000000000111',
  '10000000-0000-0000-0000-000000000011',
  'guide_validation',1,'completed','{}'::jsonb,'{}'::jsonb,clock_timestamp()
);

INSERT INTO private.oauth_guide_versions (
  id, investigation_id, source_run_id, version_number, schema_version, guide_json, content_hash
) VALUES (
  '10000000-0000-0000-0000-000000000111',
  '10000000-0000-0000-0000-000000000001',
  '10000000-0000-0000-0000-000000000011',
  1,'1.0','{}'::jsonb,repeat('a',64)
), (
  '20000000-0000-0000-0000-000000000222',
  '20000000-0000-0000-0000-000000000002',
  '20000000-0000-0000-0000-000000000022',
  1,'1.0','{}'::jsonb,repeat('b',64)
);

SET SESSION AUTHORIZATION oauth_api;

-- Column privileges must not expose either persisted capability fingerprint.
DO $privilege_check$
BEGIN
  IF has_column_privilege(current_user, 'private.oauth_investigations', 'workspace_token_hash', 'SELECT') THEN
    RAISE EXCEPTION 'oauth_api can SELECT workspace_token_hash';
  END IF;
  IF has_column_privilege(current_user, 'private.oauth_investigations', 'guide_share_token_hash', 'SELECT') THEN
    RAISE EXCEPTION 'oauth_api can SELECT guide_share_token_hash';
  END IF;
  IF NOT has_column_privilege(current_user, 'private.oauth_investigations', 'id', 'SELECT')
     OR NOT has_column_privilege(current_user, 'private.oauth_investigations', 'create_request_hash', 'SELECT') THEN
    RAISE EXCEPTION 'oauth_api lost required safe investigation SELECT privileges';
  END IF;
END $privilege_check$;

-- No validated capability context: private rows remain invisible.
SELECT set_config('oauth.capability_scope','',true);
SELECT set_config('oauth.capability_hash','',true);
DO $$
BEGIN
  IF (SELECT count(*) FROM private.oauth_investigations) <> 0 THEN
    RAISE EXCEPTION 'RLS leaked investigations without capability context';
  END IF;
END $$;

-- Workspace A can see its own investigation/run/guide, never Workspace B.
SELECT set_config('oauth.capability_scope','workspace',true);
SELECT set_config('oauth.capability_hash',repeat('11',32),true);
DO $$
BEGIN
  IF (SELECT count(*) FROM private.oauth_investigations) <> 1 THEN
    RAISE EXCEPTION 'Workspace capability did not isolate investigation rows';
  END IF;
  IF (SELECT count(*) FROM private.oauth_investigation_runs) <> 1 THEN
    RAISE EXCEPTION 'Workspace capability did not isolate run rows';
  END IF;
  IF (SELECT count(*) FROM private.oauth_guide_versions) <> 1 THEN
    RAISE EXCEPTION 'Workspace capability could not read its guide pointer';
  END IF;
END $$;

-- Read-only share capability can read the published guide and completed
-- guide-validation record, but cannot inspect investigation details, runs,
-- events, or the review-state view.
SELECT set_config('oauth.capability_scope','guide',true);
SELECT set_config('oauth.capability_hash',repeat('aa',32),true);
DO $$
BEGIN
  IF (SELECT count(*) FROM private.oauth_guide_versions) <> 1 THEN
    RAISE EXCEPTION 'Guide-share capability did not isolate its published guide';
  END IF;
  IF (SELECT count(*) FROM private.oauth_guide_versions WHERE id='20000000-0000-0000-0000-000000000222') <> 0 THEN
    RAISE EXCEPTION 'Foreign guide-share capability exposed another workspace guide version';
  END IF;
  IF (SELECT count(*) FROM private.oauth_investigations) <> 0 THEN
    RAISE EXCEPTION 'Guide-share capability exposed investigation details';
  END IF;
  IF (SELECT count(*) FROM private.oauth_investigation_runs) <> 0 THEN
    RAISE EXCEPTION 'Guide-share capability exposed run data';
  END IF;
  IF (SELECT count(*) FROM private.oauth_investigation_stage_runs) <> 1 THEN
    RAISE EXCEPTION 'Guide-share capability could not read the validation projection';
  END IF;
  IF (SELECT count(*) FROM private.oauth_investigation_run_review_state) <> 0 THEN
    RAISE EXCEPTION 'Guide-share capability exposed review state';
  END IF;
END $$;

-- A guide-share bearer cannot be registered or used as a management token.
SELECT set_config('oauth.capability_scope','workspace',true);
SELECT set_config('oauth.capability_hash',repeat('aa',32),true);
DO $$
BEGIN
  IF (SELECT count(*) FROM private.oauth_api_reject_guide_token) <> 1 THEN
    RAISE EXCEPTION 'Guide-share bearer was not recognized as invalid for management scope';
  END IF;
END $$;

-- The management bearer is not interchangeable with its derived guide bearer.
-- Test it under guide scope; workspace scope is intentionally allowed to read
-- the workspace's own guide pointer (asserted above).
SELECT set_config('oauth.capability_scope','guide',true);
SELECT set_config('oauth.capability_hash',repeat('11',32),true);
DO $$
BEGIN
  IF (SELECT count(*) FROM private.oauth_guide_versions) <> 0 THEN
    RAISE EXCEPTION 'Workspace bearer was accepted as a guide-share bearer';
  END IF;
END $$;

RESET SESSION AUTHORIZATION;
ROLLBACK;
