\set ON_ERROR_STOP on

-- API 2/3 read projection smoke tests.
-- All fixtures are synthetic and are created only in the disposable PostgreSQL 17 CI database.
-- The API session below uses explicit granted columns and the narrow review-state view.

INSERT INTO private.oauth_applications (
  id,canonical_name,normalized_name,identity_key,canonical_domain,website_url,developer_url,composio_toolkit_slug
) VALUES (
  gen_random_uuid(),'CI OAuth App','ci oauth app','ci:api2-3:resolved-app',
  'ci.example.test','https://ci.example.test','https://developer.ci.example.test','ci_oauth_app'
) RETURNING id AS api23_app_id \gset

INSERT INTO private.oauth_investigations (
  id,application_id,submitted_input,submitted_url,scenario_input
) VALUES (
  gen_random_uuid(),:'api23_app_id'::uuid,'CI OAuth App','https://ci.example.test',
  '{"purpose":"API 2–3 read projection smoke test"}'::jsonb
) RETURNING id AS api23_investigation_id \gset

INSERT INTO private.oauth_investigation_runs (
  id,investigation_id,run_number,execution_mode,status,last_event_sequence,started_at,metadata
) VALUES (
  gen_random_uuid(),:'api23_investigation_id'::uuid,1,'initial','needs_review',12,clock_timestamp(),
  jsonb_build_object('review_state',jsonb_build_object('reviews',jsonb_build_array(
    jsonb_build_object(
      'review_id','11111111-1111-4111-8111-111111111111',
      'review_type','scenario_clarification','status','pending','title','Investigation-level review',
      'prompt','Choose a test scope.',
      'context',jsonb_build_object('reason_code','missing_information','requested_action','Select a scope',
        'blocking_scope','investigation','can_continue_without_resolution',false),
      'required_input',jsonb_build_object('inputs',jsonb_build_array(
        jsonb_build_object('input_key','scope','input_type','single_select','required',true,
          'options',jsonb_build_array(jsonb_build_object('value','read','label','Read only')))
      )),
      'created_at',clock_timestamp(),'responded_at',null,'metadata','{}'::jsonb
    )
  )))
) RETURNING id AS api23_run_id \gset

INSERT INTO private.oauth_investigation_stage_runs (
  id,run_id,stage_name,attempt_number,status,input_json,review_state,started_at
) VALUES (
  gen_random_uuid(),:'api23_run_id'::uuid,'application_resolution',1,NULL,'{}'::jsonb,
  jsonb_build_object('reviews',jsonb_build_array(
    jsonb_build_object(
      'review_id','22222222-2222-4222-8222-222222222222',
      'review_type','application_identity','status','pending','title','Stage-level review',
      'prompt','Confirm the application identity.',
      'context',jsonb_build_object('reason_code','ambiguous_identity','requested_action','Confirm identity',
        'blocking_scope','stage','can_continue_without_resolution',false),
      'required_input',jsonb_build_object('inputs','[]'::jsonb),
      'created_at',clock_timestamp(),'responded_at',null,'metadata','{}'::jsonb
    )
  )),
  clock_timestamp()
);

INSERT INTO private.oauth_guide_versions (
  id,investigation_id,source_run_id,version_number,schema_version,guide_json,
  readiness_score,readiness_breakdown,content_hash
) VALUES (
  gen_random_uuid(),:'api23_investigation_id'::uuid,:'api23_run_id'::uuid,1,'1.0',
  '{"schema_version":"1.0","metadata":{}}'::jsonb,80,'{"checks":3}'::jsonb,repeat('a',64)
) RETURNING id AS api23_guide_id \gset

-- Second investigation confirms unresolved application identity and a null guide pointer.
INSERT INTO private.oauth_investigations (
  id,application_id,submitted_input,scenario_input
) VALUES (
  gen_random_uuid(),NULL,'Unresolved CI App','{}'::jsonb
) RETURNING id AS api23_unresolved_investigation_id \gset

INSERT INTO private.oauth_investigation_runs (
  id,investigation_id,run_number,execution_mode,status,last_event_sequence,completed_at
) VALUES (
  gen_random_uuid(),:'api23_unresolved_investigation_id'::uuid,1,'initial','completed',0,clock_timestamp()
);

SET SESSION AUTHORIZATION oauth_api;

-- API 2 list projection: current application identity, latest run status and guide pointer.
WITH rows AS (
  SELECT jsonb_build_object(
    'investigation_id',i.id,
    'application_id',i.application_id,
    'application',CASE WHEN a.id IS NULL THEN NULL ELSE jsonb_build_object(
      'canonical_name',a.canonical_name,'canonical_domain',a.canonical_domain,'website_url',a.website_url
    ) END,
    'investigation_status',r.status,
    'created_at',i.created_at,
    'latest_run',CASE WHEN r.id IS NULL THEN NULL ELSE jsonb_build_object(
      'run_id',r.id,'run_number',r.run_number,'status',r.status
    ) END,
    'published_guide',CASE WHEN g.id IS NULL THEN NULL ELSE jsonb_build_object(
      'guide_version_id',g.id,'version_number',g.version_number,'published_at',g.published_at
    ) END
  ) AS item
  FROM private.oauth_investigations i
  LEFT JOIN private.oauth_applications a ON a.id=i.application_id
  LEFT JOIN LATERAL (
    SELECT id,run_number,status FROM private.oauth_investigation_runs
    WHERE investigation_id=i.id ORDER BY run_number DESC LIMIT 1
  ) r ON true
  LEFT JOIN LATERAL (
    SELECT id,version_number,published_at FROM private.oauth_guide_versions
    WHERE investigation_id=i.id ORDER BY version_number DESC LIMIT 1
  ) g ON true
  WHERE i.id IN (:'api23_investigation_id'::uuid, :'api23_unresolved_investigation_id'::uuid)
)
SELECT 1/(CASE WHEN
  (SELECT count(*) FROM rows)=2
  AND (SELECT item->>'investigation_status' FROM rows
       WHERE item->>'investigation_id'=:'api23_investigation_id')='needs_review'
  AND (SELECT item->'application'->>'canonical_name' FROM rows
       WHERE item->>'investigation_id'=:'api23_investigation_id')='CI OAuth App'
  AND (SELECT item->'published_guide'->>'guide_version_id' FROM rows
       WHERE item->>'investigation_id'=:'api23_investigation_id')=:'api23_guide_id'
  AND (SELECT item->'application' FROM rows
       WHERE item->>'investigation_id'=:'api23_unresolved_investigation_id')='null'::jsonb
  AND (SELECT item->'published_guide' FROM rows
       WHERE item->>'investigation_id'=:'api23_unresolved_investigation_id')='null'::jsonb
  THEN 1 ELSE 0 END);

-- API 3 detail projection: latest run, latest attempt per stage, active current stage,
-- and pending reviews from both existing review storage locations.
WITH base AS (
  SELECT i.id AS investigation_id,i.application_id,i.submitted_input,i.submitted_url,
         i.scenario_input,i.created_at,i.updated_at,
         a.canonical_name,a.normalized_name,a.canonical_domain,a.website_url,a.developer_url,a.composio_toolkit_slug,
         r.id AS run_id,r.run_number,r.execution_mode,r.status AS run_status,
         r.started_at,r.completed_at,r.last_event_sequence
  FROM private.oauth_investigations i
  LEFT JOIN private.oauth_applications a ON a.id=i.application_id
  LEFT JOIN LATERAL (
    SELECT id,run_number,execution_mode,status,started_at,completed_at,last_event_sequence
    FROM private.oauth_investigation_runs
    WHERE investigation_id=i.id ORDER BY run_number DESC LIMIT 1
  ) r ON true
  WHERE i.id=:'api23_investigation_id'::uuid
),
stage_rows AS (
  SELECT DISTINCT ON (s.stage_name)
    s.stage_name,s.attempt_number,s.status,s.started_at,s.completed_at
  FROM private.oauth_investigation_stage_runs s
  JOIN base b ON b.run_id=s.run_id
  ORDER BY s.stage_name,s.attempt_number DESC
),
reviews AS (
  SELECT q AS review
  FROM private.oauth_investigation_run_review_state v
  JOIN base b ON b.run_id=v.run_id
  CROSS JOIN LATERAL jsonb_array_elements(coalesce(v.review_state->'reviews','[]'::jsonb)) q
  WHERE q->>'status'='pending'
  UNION ALL
  SELECT q AS review
  FROM private.oauth_investigation_stage_runs s
  JOIN base b ON b.run_id=s.run_id
  CROSS JOIN LATERAL jsonb_array_elements(coalesce(s.review_state->'reviews','[]'::jsonb)) q
  WHERE q->>'status'='pending'
),
detail AS (
  SELECT jsonb_build_object(
    'investigation_id',b.investigation_id,'application_id',b.application_id,
    'submitted_input',b.submitted_input,'submitted_url',b.submitted_url,
    'scenario_input',b.scenario_input,'created_at',b.created_at,'updated_at',b.updated_at,
    'application',CASE WHEN b.application_id IS NULL THEN NULL ELSE jsonb_build_object(
      'canonical_name',b.canonical_name,'normalized_name',b.normalized_name,
      'canonical_domain',b.canonical_domain,'website_url',b.website_url,
      'developer_url',b.developer_url,'composio_toolkit_slug',b.composio_toolkit_slug
    ) END,
    'investigation_status',b.run_status,
    'latest_run',CASE WHEN b.run_id IS NULL THEN NULL ELSE jsonb_build_object(
      'run_id',b.run_id,'run_number',b.run_number,'execution_mode',b.execution_mode,
      'status',b.run_status,'started_at',b.started_at,'completed_at',b.completed_at,
      'last_event_sequence',b.last_event_sequence,
      'current_stage',(SELECT stage_name FROM stage_rows
        WHERE status IS NULL AND started_at IS NOT NULL
        ORDER BY CASE stage_name
          WHEN 'application_resolution' THEN 1 WHEN 'documentation_discovery' THEN 2
          WHEN 'managed_oauth_lookup' THEN 3 WHEN 'evidence_extraction' THEN 4
          WHEN 'test_planning' THEN 5 WHEN 'browser_execution' THEN 6
          WHEN 'guide_composition' THEN 7 WHEN 'guide_validation' THEN 8
          WHEN 'guide_publication' THEN 9 END LIMIT 1)
    ) END,
    'stage_progress',(SELECT coalesce(jsonb_agg(jsonb_build_object(
      'stage_name',stage_name,'attempt_number',attempt_number,'status',status,
      'started_at',started_at,'completed_at',completed_at
    ) ORDER BY CASE stage_name
      WHEN 'application_resolution' THEN 1 WHEN 'documentation_discovery' THEN 2
      WHEN 'managed_oauth_lookup' THEN 3 WHEN 'evidence_extraction' THEN 4
      WHEN 'test_planning' THEN 5 WHEN 'browser_execution' THEN 6
      WHEN 'guide_composition' THEN 7 WHEN 'guide_validation' THEN 8
      WHEN 'guide_publication' THEN 9 END),'[]'::jsonb) FROM stage_rows),
    'pending_reviews',(SELECT coalesce(jsonb_agg(jsonb_build_object(
      'review_id',review->>'review_id','review_type',review->>'review_type',
      'reason_code',review#>>'{context,reason_code}','title',review->>'title',
      'description',review->>'prompt','requested_action',review#>>'{context,requested_action}',
      'required_inputs',coalesce(review#>'{required_input,inputs}','[]'::jsonb),
      'blocking_scope',review#>>'{context,blocking_scope}',
      'can_continue_without_resolution',(review#>>'{context,can_continue_without_resolution}')::boolean,
      'created_at',review->>'created_at'
    ) ORDER BY review->>'created_at',review->>'review_id'),'[]'::jsonb) FROM reviews),
    'published_guide',(SELECT jsonb_build_object(
      'guide_version_id',g.id,'version_number',g.version_number,'published_at',g.published_at
    ) FROM private.oauth_guide_versions g WHERE g.investigation_id=b.investigation_id
      ORDER BY g.version_number DESC LIMIT 1)
  ) AS body
  FROM base b
)
SELECT 1/(CASE WHEN
  (SELECT count(*) FROM detail)=1
  AND (SELECT body->>'investigation_status' FROM detail)='needs_review'
  AND (SELECT body->'latest_run'->>'current_stage' FROM detail)='application_resolution'
  AND jsonb_array_length((SELECT body->'stage_progress' FROM detail))=1
  AND jsonb_array_length((SELECT body->'pending_reviews' FROM detail))=2
  AND (SELECT body->'pending_reviews'->0->>'description' FROM detail) IS NOT NULL
  AND (SELECT body->'published_guide'->>'guide_version_id' FROM detail)=:'api23_guide_id'
  THEN 1 ELSE 0 END);

-- The API role must not be able to read worker identity, lease fields, or run metadata directly.
SELECT 1/(CASE WHEN
  NOT has_column_privilege('oauth_api','private.oauth_investigation_runs','worker_id','SELECT')
  AND NOT has_column_privilege('oauth_api','private.oauth_investigation_runs','lease_expires_at','SELECT')
  AND NOT has_column_privilege('oauth_api','private.oauth_investigation_runs','metadata','SELECT')
  THEN 1 ELSE 0 END);

RESET SESSION AUTHORIZATION;
