\set ON_ERROR_STOP on

-- Seed a synthetic application, investigation and queued run as the disposable DB owner.
INSERT INTO private.oauth_applications(canonical_name,normalized_name,identity_key)
VALUES ('CI Synthetic OAuth App','ci synthetic oauth app','ci:synthetic-oauth-app')
RETURNING id AS app_id \gset

INSERT INTO private.oauth_investigations(application_id,submitted_input)
VALUES (:'app_id'::uuid,'CI synthetic OAuth runtime validation')
RETURNING id AS investigation_id \gset

INSERT INTO private.oauth_investigation_runs(investigation_id,run_number,execution_mode,status)
VALUES (:'investigation_id'::uuid,1,'initial','queued')
RETURNING id AS run_id \gset

-- Claim and renew a real fenced worker lease using the SECURITY DEFINER functions.
SET SESSION AUTHORIZATION oauth_worker;
SELECT run_id,lease_generation,lease_capability
FROM private.oauth_claim_next_run('ci-worker',60) \gset claim_

SELECT CASE WHEN :'claim_run_id'::uuid=:'run_id'::uuid THEN 1 ELSE 1/0 END;
SELECT * FROM private.oauth_renew_run_lease(
  :'run_id'::uuid,'ci-worker',:'claim_lease_generation'::bigint,
  :'claim_lease_capability',60
);

-- Append an event, then replay the exact same envelope and assert the original sequence is returned.
SELECT jsonb_build_object(
  'event_id',gen_random_uuid(),'event_version','1.0','event_type','investigation.started',
  'event_timestamp',clock_timestamp(),'run_id',:'run_id'::uuid,'trace_id',gen_random_uuid(),
  'stage_run_id',NULL,'parent_event_id',NULL,'sequence_number',1,
  'producer',jsonb_build_object('producer_type','orchestrator','producer_name','ci-runtime-smoke','producer_version','1.0'),
  'payload','{}'::jsonb,'artifact_refs','[]'::jsonb,'error',NULL,
  'metadata',jsonb_build_object('idempotency_key','ci-started-event-1')
) AS started_event \gset

SELECT sequence_number AS first_sequence
FROM private.oauth_append_event(:'started_event'::jsonb,'ci-worker',:'claim_lease_generation'::bigint,:'claim_lease_capability')
\gset event_

SELECT 1/(CASE WHEN replayed AND sequence_number=:'event_first_sequence'::bigint THEN 1 ELSE 0 END)
FROM private.oauth_append_event(:'started_event'::jsonb,'ci-worker',:'claim_lease_generation'::bigint,:'claim_lease_capability');

-- Reusing the event idempotency key with changed content must conflict.
CREATE TEMP TABLE ci_started_event AS SELECT :'started_event'::jsonb AS event;
CREATE TEMP TABLE ci_worker_context AS
SELECT 'ci-worker'::text AS worker_id,
       :'claim_lease_generation'::bigint AS lease_generation,
       :'claim_lease_capability'::text AS lease_capability;
UPDATE pg_temp.ci_started_event
SET event=jsonb_set(event,'{payload}','{"tampered":true}'::jsonb);
DO $event_conflict$
DECLARE v_event jsonb; v_worker text; v_generation bigint; v_capability text;
BEGIN
  SELECT event INTO v_event FROM pg_temp.ci_started_event;
  SELECT worker_id,lease_generation,lease_capability
    INTO v_worker,v_generation,v_capability FROM pg_temp.ci_worker_context;
  BEGIN
    PERFORM * FROM private.oauth_append_event(v_event,v_worker,v_generation,v_capability);
    RAISE EXCEPTION 'expected event idempotency conflict';
  EXCEPTION WHEN SQLSTATE 'P0001' THEN
    IF SQLERRM <> 'idempotency key reused with different event content' THEN RAISE; END IF;
  END;
END
$event_conflict$;

-- Publish a complete 18-section guide JSONB document and verify it is stored.
WITH guide AS (
  SELECT jsonb_build_object(
    'schema_version','1.0',
    'application',jsonb_build_object('id',:'app_id'),
    'scenario','{}'::jsonb,
    'managed_auth','{}'::jsonb,
    'overview','{}'::jsonb,
    'readiness',jsonb_build_object('score',80),
    'estimates','{}'::jsonb,
    'prerequisites','[]'::jsonb,
    'oauth_configuration','{}'::jsonb,
    'setup_steps','[]'::jsonb,
    'approval','{}'::jsonb,
    'blockers','[]'::jsonb,
    'agent_vs_human','{}'::jsonb,
    'testing','{}'::jsonb,
    'sources','[]'::jsonb,
    'evidence_summary','{}'::jsonb,
    'limitations','[]'::jsonb,
    'metadata','{}'::jsonb
  ) AS doc
), hashed AS (
  SELECT doc,encode(extensions.digest(convert_to(doc::text,'UTF8'),'sha256'),'hex') AS content_hash
  FROM guide
)
SELECT g.guide_version_id,g.version_number
FROM hashed h
CROSS JOIN LATERAL private.oauth_publish_guide(
  :'investigation_id'::uuid,:'run_id'::uuid,h.doc,h.content_hash,
  'ci-worker',:'claim_lease_generation'::bigint,:'claim_lease_capability'
) g
\gset guide_

SELECT 1/(CASE WHEN (SELECT count(*) FROM jsonb_object_keys(guide_json))=18 THEN 1 ELSE 0 END)
FROM private.oauth_guide_versions WHERE id=:'guide_guide_version_id'::uuid;

-- A direct worker UPDATE against the immutable guide table must be denied.
DO $immutable_guide$
BEGIN
  BEGIN
    UPDATE private.oauth_guide_versions SET readiness_score=1
    WHERE id=current_setting('oauth.ci_guide_id',true)::uuid;
    RAISE EXCEPTION 'expected guide immutability privilege failure';
  EXCEPTION WHEN insufficient_privilege THEN
    NULL;
  END;
END
$immutable_guide$;

-- Create an investigation-level single_select review, then transition the run to needs_review.
SELECT gen_random_uuid() AS review_id \gset
SELECT jsonb_build_object(
  'event_id',gen_random_uuid(),'event_version','1.0','event_type','review.required',
  'event_timestamp',clock_timestamp(),'run_id',:'run_id'::uuid,'trace_id',gen_random_uuid(),
  'stage_run_id',NULL,'parent_event_id',NULL,'sequence_number',1,
  'producer',jsonb_build_object('producer_type','orchestrator','producer_name','ci-runtime-smoke','producer_version','1.0'),
  'payload',jsonb_build_object(
    'review_id',:'review_id'::uuid,'review_type','scenario_clarification','reason_code','ci_runtime_test',
    'title','CI runtime review','description','Choose a synthetic access scope for validation.',
    'requested_action','Select one option','required_inputs',jsonb_build_array(jsonb_build_object(
      'input_key','scope','input_type','single_select','label','Access scope','required',true,
      'options',jsonb_build_array(jsonb_build_object('value','read','label','Read only'))
    )),
    'blocking_scope','investigation','can_continue_without_resolution',false,
    'created_at','2026-12-06T15:00:00Z'
  ),
  'artifact_refs','[]'::jsonb,'error',NULL,
  'metadata',jsonb_build_object('idempotency_key','ci-review-required-1')
) AS review_event \gset

SELECT * FROM private.oauth_append_event(
  :'review_event'::jsonb,'ci-worker',:'claim_lease_generation'::bigint,:'claim_lease_capability'
);

SELECT jsonb_build_object(
  'event_id',gen_random_uuid(),'event_version','1.0','event_type','investigation.needs_review',
  'event_timestamp',clock_timestamp(),'run_id',:'run_id'::uuid,'trace_id',gen_random_uuid(),
  'stage_run_id',NULL,'parent_event_id',NULL,'sequence_number',1,
  'producer',jsonb_build_object('producer_type','orchestrator','producer_name','ci-runtime-smoke','producer_version','1.0'),
  'payload','{}'::jsonb,'artifact_refs','[]'::jsonb,'error',NULL,
  'metadata',jsonb_build_object('idempotency_key','ci-needs-review-1')
) AS needs_review_event \gset

SELECT * FROM private.oauth_append_event(
  :'needs_review_event'::jsonb,'ci-worker',:'claim_lease_generation'::bigint,:'claim_lease_capability'
);

-- Resolve the review as the API role. The decision must equal the selected single_select option.
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION oauth_api;
CREATE TEMP TABLE ci_review_context AS
SELECT :'investigation_id'::uuid AS investigation_id, :'review_id'::uuid AS review_id;

-- Missing server-derived resolution must fail closed and leave the review pending.
DO $review_missing_resolution$
DECLARE v_investigation uuid; v_review uuid;
BEGIN
  SELECT investigation_id,review_id INTO v_investigation,v_review FROM pg_temp.ci_review_context;
  BEGIN
    PERFORM * FROM private.oauth_respond_to_review(
      v_investigation,v_review,'complete',
      '{"decision":"read","submitted_inputs":{"scope":"read"},"resolution_summary":"CI selected read-only access."}'::jsonb,
      'ci-review-missing-resolution',repeat('c',64)
    );
    RAISE EXCEPTION 'expected missing resolution to be rejected';
  EXCEPTION WHEN SQLSTATE '22023' THEN
    NULL;
  END;
END
$review_missing_resolution$;

-- An option value not present in required_input must fail without resolving the review.
DO $review_invalid_option$
DECLARE v_investigation uuid; v_review uuid;
BEGIN
  SELECT investigation_id,review_id INTO v_investigation,v_review FROM pg_temp.ci_review_context;
  BEGIN
    PERFORM * FROM private.oauth_respond_to_review(
      v_investigation,v_review,'complete',
      '{"resolution":"selected_option","decision":"write","submitted_inputs":{"scope":"write"},"resolution_summary":"CI selected write access."}'::jsonb,
      'ci-review-invalid-option',repeat('d',64)
    );
    RAISE EXCEPTION 'expected invalid option to be rejected';
  EXCEPTION WHEN SQLSTATE '22023' THEN
    NULL;
  END;
END
$review_invalid_option$;

-- The valid request is accepted and the complete eight-field response is persisted.
SELECT api_response AS first_review_api_response
FROM private.oauth_respond_to_review(
  :'investigation_id'::uuid,:'review_id'::uuid,'complete',
  '{"resolution":"selected_option","decision":"read","submitted_inputs":{"scope":"read"},"resolution_summary":"CI selected read-only access."}'::jsonb,
  'ci-review-response-1',repeat('a',64)
)
\gset review_

SELECT 1/(CASE WHEN (SELECT count(*) FROM jsonb_object_keys(:'review_first_review_api_response'::jsonb))=8
  AND :'review_first_review_api_response'::jsonb->>'review_state'='completed'
  AND :'review_first_review_api_response'::jsonb->>'investigation_status'='needs_review'
  AND (SELECT count(*) FROM jsonb_object_keys(:'review_first_review_api_response'::jsonb->'latest_run'))=6
  AND :'review_first_review_api_response'::jsonb#>>'{latest_run,run_id}'=:'run_id'
  AND (:'review_first_review_api_response'::jsonb->>'sequence_number')::bigint=
      (:'review_first_review_api_response'::jsonb#>>'{latest_run,last_sequence_number}')::bigint
  THEN 1 ELSE 0 END);

-- Exact review-response retry must replay the byte-equivalent JSON value, not a reconstructed snapshot.
SELECT 1/(CASE WHEN replayed AND api_response=:'review_first_review_api_response'::jsonb
  THEN 1 ELSE 0 END)
FROM private.oauth_respond_to_review(
  :'investigation_id'::uuid,:'review_id'::uuid,'complete',
  '{"resolution":"selected_option","decision":"read","submitted_inputs":{"scope":"read"},"resolution_summary":"CI selected read-only access."}'::jsonb,
  'ci-review-response-1',repeat('a',64)
);

-- Reusing the same review idempotency key with a different request hash must conflict.
DO $review_conflict$
DECLARE v_investigation uuid; v_review uuid;
BEGIN
  SELECT investigation_id,review_id INTO v_investigation,v_review FROM pg_temp.ci_review_context;
  BEGIN
    PERFORM * FROM private.oauth_respond_to_review(
      v_investigation,v_review,'complete',
      '{"resolution":"selected_option","decision":"read","submitted_inputs":{"scope":"read"},"resolution_summary":"CI selected read-only access."}'::jsonb,
      'ci-review-response-1',repeat('b',64)
    );
    RAISE EXCEPTION 'expected review idempotency conflict';
  EXCEPTION WHEN SQLSTATE 'P0001' THEN
    IF SQLERRM <> 'idempotency key reused with different request' THEN RAISE; END IF;
  END;
END
$review_conflict$;

-- Reclaim the needs_review run using its explicit resume marker; the generation must rotate.
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION oauth_worker;
SELECT run_id,lease_generation,lease_capability
FROM private.oauth_claim_next_run('ci-worker-2',60) \gset resumed_

SELECT 1/(CASE WHEN :'resumed_run_id'::uuid=:'run_id'::uuid
  AND :'resumed_lease_generation'::bigint>:'claim_lease_generation'::bigint
  AND :'resumed_lease_capability'<>:'claim_lease_capability' THEN 1 ELSE 0 END);

-- Create a second review and exercise the frozen dismiss contract (response must be JSON null).
SELECT gen_random_uuid() AS dismiss_review_id \gset
SELECT jsonb_build_object(
  'event_id',gen_random_uuid(),'event_version','1.0','event_type','review.required',
  'event_timestamp',clock_timestamp(),'run_id',:'run_id'::uuid,'trace_id',gen_random_uuid(),
  'stage_run_id',NULL,'parent_event_id',NULL,'sequence_number',1,
  'producer',jsonb_build_object('producer_type','orchestrator','producer_name','ci-runtime-smoke','producer_version','1.0'),
  'payload',jsonb_build_object(
    'review_id',:'dismiss_review_id'::uuid,'review_type','scenario_clarification','reason_code','ci_runtime_dismiss_test',
    'title','CI dismissal review','description','Dismissal contract smoke test.',
    'requested_action','Select one option or dismiss','required_inputs',jsonb_build_array(jsonb_build_object(
      'input_key','scope','input_type','single_select','label','Access scope','required',true,
      'options',jsonb_build_array(jsonb_build_object('value','read','label','Read only'))
    )),
    'blocking_scope','investigation','can_continue_without_resolution',false,
    'created_at','2026-12-06T15:10:00Z'
  ),
  'artifact_refs','[]'::jsonb,'error',NULL,
  'metadata',jsonb_build_object('idempotency_key','ci-review-required-dismiss-2')
) AS dismiss_review_event \gset

SELECT * FROM private.oauth_append_event(
  :'dismiss_review_event'::jsonb,'ci-worker-2',:'resumed_lease_generation'::bigint,:'resumed_lease_capability'
);

SELECT jsonb_build_object(
  'event_id',gen_random_uuid(),'event_version','1.0','event_type','investigation.needs_review',
  'event_timestamp',clock_timestamp(),'run_id',:'run_id'::uuid,'trace_id',gen_random_uuid(),
  'stage_run_id',NULL,'parent_event_id',NULL,'sequence_number',1,
  'producer',jsonb_build_object('producer_type','orchestrator','producer_name','ci-runtime-smoke','producer_version','1.0'),
  'payload','{}'::jsonb,'artifact_refs','[]'::jsonb,'error',NULL,
  'metadata',jsonb_build_object('idempotency_key','ci-needs-review-dismiss-2')
) AS dismiss_needs_review_event \gset

SELECT * FROM private.oauth_append_event(
  :'dismiss_needs_review_event'::jsonb,'ci-worker-2',:'resumed_lease_generation'::bigint,:'resumed_lease_capability'
);

RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION oauth_api;
SELECT api_response AS dismiss_api_response
FROM private.oauth_respond_to_review(
  :'investigation_id'::uuid,:'dismiss_review_id'::uuid,'dismiss',NULL,
  'ci-review-dismiss-2',repeat('e',64)
)
\gset dismiss_

SELECT 1/(CASE WHEN (SELECT count(*) FROM jsonb_object_keys(:'dismiss_dismiss_api_response'::jsonb))=8
  AND :'dismiss_dismiss_api_response'::jsonb->>'review_state'='dismissed'
  AND (SELECT count(*) FROM jsonb_object_keys(:'dismiss_dismiss_api_response'::jsonb->'latest_run'))=6
  AND :'dismiss_dismiss_api_response'::jsonb->>'investigation_status'='needs_review'
  THEN 1 ELSE 0 END);

SELECT 1/(CASE WHEN replayed AND api_response=:'dismiss_dismiss_api_response'::jsonb
  THEN 1 ELSE 0 END)
FROM private.oauth_respond_to_review(
  :'investigation_id'::uuid,:'dismiss_review_id'::uuid,'dismiss',NULL,
  'ci-review-dismiss-2',repeat('e',64)
);

RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION oauth_worker;
SELECT run_id,lease_generation,lease_capability
FROM private.oauth_claim_next_run('ci-worker-3',60) \gset final_claim_

SELECT 1/(CASE WHEN :'final_claim_run_id'::uuid=:'run_id'::uuid
  AND :'final_claim_lease_generation'::bigint>:'resumed_lease_generation'::bigint
  THEN 1 ELSE 0 END);

-- Optional single_select may be omitted; the server derives provided_information and an empty decision.
SELECT gen_random_uuid() AS optional_review_id \gset
SELECT jsonb_build_object(
  'event_id',gen_random_uuid(),'event_version','1.0','event_type','review.required',
  'event_timestamp',clock_timestamp(),'run_id',:'run_id'::uuid,'trace_id',gen_random_uuid(),
  'stage_run_id',NULL,'parent_event_id',NULL,'sequence_number',1,
  'producer',jsonb_build_object('producer_type','orchestrator','producer_name','ci-runtime-smoke','producer_version','1.0'),
  'payload',jsonb_build_object(
    'review_id',:'optional_review_id'::uuid,'review_type','scenario_clarification','reason_code','ci_optional_input_test',
    'title','CI optional input review','description','Validate omitted optional single-select input.',
    'requested_action','Optionally select an access scope',
    'required_inputs',jsonb_build_array(jsonb_build_object(
      'input_key','optional_scope','input_type','single_select','label','Optional access scope','required',false,
      'options',jsonb_build_array(jsonb_build_object('value','read','label','Read only'))
    )),
    'blocking_scope','investigation','can_continue_without_resolution',false,
    'created_at','2026-12-06T15:20:00Z'
  ),
  'artifact_refs','[]'::jsonb,'error',NULL,
  'metadata',jsonb_build_object('idempotency_key','ci-review-required-optional-3')
) AS optional_review_event \gset

SELECT * FROM private.oauth_append_event(
  :'optional_review_event'::jsonb,'ci-worker-3',:'final_claim_lease_generation'::bigint,:'final_claim_lease_capability'
);

SELECT jsonb_build_object(
  'event_id',gen_random_uuid(),'event_version','1.0','event_type','investigation.needs_review',
  'event_timestamp',clock_timestamp(),'run_id',:'run_id'::uuid,'trace_id',gen_random_uuid(),
  'stage_run_id',NULL,'parent_event_id',NULL,'sequence_number',1,
  'producer',jsonb_build_object('producer_type','orchestrator','producer_name','ci-runtime-smoke','producer_version','1.0'),
  'payload','{}'::jsonb,'artifact_refs','[]'::jsonb,'error',NULL,
  'metadata',jsonb_build_object('idempotency_key','ci-needs-review-optional-3')
) AS optional_needs_review_event \gset

SELECT * FROM private.oauth_append_event(
  :'optional_needs_review_event'::jsonb,'ci-worker-3',:'final_claim_lease_generation'::bigint,:'final_claim_lease_capability'
);

RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION oauth_api;
SELECT api_response AS optional_review_api_response
FROM private.oauth_respond_to_review(
  :'investigation_id'::uuid,:'optional_review_id'::uuid,'complete',
  '{"resolution":"provided_information","decision":{},"submitted_inputs":{},"resolution_summary":"No optional selection was needed."}'::jsonb,
  'ci-review-optional-3',repeat('f',64)
)
\gset optional_

SELECT 1/(CASE WHEN :'optional_optional_review_api_response'::jsonb->>'review_state'='completed'
  AND :'optional_optional_review_api_response'::jsonb->>'investigation_status'='needs_review'
  AND :'optional_optional_review_api_response'::jsonb#>>'{latest_run,last_sequence_number}'=
      :'optional_optional_review_api_response'::jsonb->>'sequence_number'
  THEN 1 ELSE 0 END);

-- Leave the fixture run actively leased (not queued/reclaimable) so later concurrency
-- tests operate only on the run they create.
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION oauth_worker;
SELECT run_id,lease_generation,lease_capability
FROM private.oauth_claim_next_run('ci-worker-4',60) \gset optional_claim_

SELECT 1/(CASE WHEN :'optional_claim_run_id'::uuid=:'run_id'::uuid
  AND :'optional_claim_lease_generation'::bigint>:'final_claim_lease_generation'::bigint
  THEN 1 ELSE 0 END);

RESET SESSION AUTHORIZATION;
SELECT 'runtime smoke tests passed' AS result;
