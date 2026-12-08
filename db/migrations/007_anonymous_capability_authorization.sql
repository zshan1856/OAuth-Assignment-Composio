-- Migration 007: anonymous capability authorization.
-- Candidate only. Validate in disposable PostgreSQL 17 CI before any shared deployment.
BEGIN;

ALTER TABLE private.oauth_investigations
  ADD COLUMN workspace_token_hash bytea,
  ADD COLUMN guide_share_token_hash bytea;

ALTER TABLE private.oauth_investigations
  ADD CONSTRAINT oauth_investigations_capability_hashes_ck
  CHECK (
    (workspace_token_hash IS NULL OR octet_length(workspace_token_hash)=32)
    AND (guide_share_token_hash IS NULL OR octet_length(guide_share_token_hash)=32)
    AND ((workspace_token_hash IS NULL) = (guide_share_token_hash IS NULL))
  );

CREATE INDEX oauth_investigations_workspace_created_idx
  ON private.oauth_investigations(workspace_token_hash, created_at DESC, id DESC)
  WHERE workspace_token_hash IS NOT NULL;

-- Legacy prototype rows remain NULL and invisible to browser API roles.
-- The view below exposes only IDs matching the guide-share capability.
CREATE OR REPLACE VIEW private.oauth_api_guide_access
WITH (security_barrier=true) AS
SELECT id AS investigation_id
FROM private.oauth_investigations
WHERE current_setting('oauth.capability_scope', true)='guide'
  AND guide_share_token_hash =
    CASE
      WHEN current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
      THEN decode(current_setting('oauth.capability_hash', true),'hex')
    END;
ALTER VIEW private.oauth_api_guide_access OWNER TO oauth_function_owner;
GRANT SELECT ON private.oauth_api_guide_access TO oauth_api;

-- Reject a guide-share bearer when it is presented to a management endpoint.
-- This view reveals only a boolean-like row, never the investigation identifier.
CREATE OR REPLACE VIEW private.oauth_api_reject_guide_token
WITH (security_barrier=true) AS
SELECT true AS is_guide_token
FROM private.oauth_investigations
WHERE current_setting('oauth.capability_scope', true)='workspace'
  AND guide_share_token_hash =
    CASE
      WHEN current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
      THEN decode(current_setting('oauth.capability_hash', true),'hex')
    END
LIMIT 1;
ALTER VIEW private.oauth_api_reject_guide_token OWNER TO oauth_function_owner;
GRANT SELECT ON private.oauth_api_reject_guide_token TO oauth_api;

-- Remove Migration 003's broad public-prototype read policies.
DROP POLICY IF EXISTS oauth_investigations_api_read ON private.oauth_investigations;
DROP POLICY IF EXISTS oauth_investigation_runs_api_read ON private.oauth_investigation_runs;
DROP POLICY IF EXISTS oauth_investigation_stage_runs_api_read ON private.oauth_investigation_stage_runs;
DROP POLICY IF EXISTS oauth_investigation_events_api_read ON private.oauth_investigation_events;
DROP POLICY IF EXISTS oauth_guide_sources_api_read ON private.oauth_guide_sources;
DROP POLICY IF EXISTS oauth_evidence_claims_api_read ON private.oauth_evidence_claims;
DROP POLICY IF EXISTS oauth_test_runs_api_read ON private.oauth_test_runs;
DROP POLICY IF EXISTS oauth_guide_versions_api_read ON private.oauth_guide_versions;

DROP POLICY IF EXISTS oauth_investigations_api_insert ON private.oauth_investigations;
DROP POLICY IF EXISTS oauth_runs_api_insert ON private.oauth_investigation_runs;

-- API RLS context is set transaction-locally by FastAPI only after bearer
-- validation. Hash values are lowercase 64-character hex SHA-256 fingerprints.
CREATE POLICY oauth_investigations_api_capability_read
ON private.oauth_investigations FOR SELECT TO oauth_api
USING (
  current_setting('oauth.capability_scope', true)='workspace'
  AND workspace_token_hash =
    CASE
      WHEN current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
      THEN decode(current_setting('oauth.capability_hash', true),'hex')
    END
);

CREATE POLICY oauth_investigations_api_capability_insert
ON private.oauth_investigations FOR INSERT TO oauth_api
WITH CHECK (
  current_setting('oauth.capability_scope', true)='workspace'
  AND workspace_token_hash =
    CASE
      WHEN current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
      THEN decode(current_setting('oauth.capability_hash', true),'hex')
    END
  AND octet_length(guide_share_token_hash)=32
);

CREATE POLICY oauth_runs_api_capability_read
ON private.oauth_investigation_runs FOR SELECT TO oauth_api
USING (
  EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_investigation_runs.investigation_id
  )
);

CREATE POLICY oauth_runs_api_capability_insert
ON private.oauth_investigation_runs FOR INSERT TO oauth_api
WITH CHECK (
  status='queued' AND worker_id IS NULL AND lease_generation=0
  AND EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_investigation_runs.investigation_id
  )
);

CREATE POLICY oauth_stage_runs_api_capability_read
ON private.oauth_investigation_stage_runs FOR SELECT TO oauth_api
USING (
  EXISTS (
    SELECT 1 FROM private.oauth_investigation_runs r
    JOIN private.oauth_investigations i ON i.id=r.investigation_id
    WHERE r.id=oauth_investigation_stage_runs.run_id
  )
  OR (
    current_setting('oauth.capability_scope', true)='guide'
    AND stage_name='guide_validation' AND status='completed'
    AND EXISTS (
      SELECT 1 FROM private.oauth_guide_versions g
      WHERE g.source_run_id=oauth_investigation_stage_runs.run_id
    )
  )
);

CREATE POLICY oauth_events_api_capability_read
ON private.oauth_investigation_events FOR SELECT TO oauth_api
USING (
  EXISTS (
    SELECT 1 FROM private.oauth_investigation_runs r
    JOIN private.oauth_investigations i ON i.id=r.investigation_id
    WHERE r.id=oauth_investigation_events.run_id
  )
);

CREATE POLICY oauth_sources_api_capability_read
ON private.oauth_guide_sources FOR SELECT TO oauth_api
USING (
  EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_sources.investigation_id
  )
);

CREATE POLICY oauth_evidence_api_capability_read
ON private.oauth_evidence_claims FOR SELECT TO oauth_api
USING (
  EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_evidence_claims.investigation_id
  )
);

CREATE POLICY oauth_tests_api_capability_read
ON private.oauth_test_runs FOR SELECT TO oauth_api
USING (
  EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_test_runs.investigation_id
  )
);

CREATE POLICY oauth_guides_api_capability_read
ON private.oauth_guide_versions FOR SELECT TO oauth_api
USING (
  EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_versions.investigation_id
  )
  OR EXISTS (
    SELECT 1 FROM private.oauth_api_guide_access a
    WHERE a.investigation_id=oauth_guide_versions.investigation_id
  )
);

-- API 1 may write the two server-computed fingerprints, but cannot read them.
GRANT INSERT (workspace_token_hash, guide_share_token_hash)
  ON private.oauth_investigations TO oauth_api;

-- The existing narrow review-state view must retain owner execution because
-- oauth_api intentionally cannot SELECT runs.metadata (it contains lease data).
-- Scope it explicitly to the management capability instead of enabling
-- security_invoker, which would require granting access to protected metadata.
CREATE OR REPLACE VIEW private.oauth_investigation_run_review_state AS
SELECT r.id AS run_id, r.investigation_id, r.metadata->'review_state' AS review_state
FROM private.oauth_investigation_runs r
JOIN private.oauth_investigations i ON i.id=r.investigation_id
WHERE i.workspace_token_hash =
  CASE
    WHEN current_setting('oauth.capability_scope', true)='workspace'
      AND current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
    THEN decode(current_setting('oauth.capability_hash', true),'hex')
  END;


-- Preserve the existing API 9 signature while enforcing workspace ownership
-- inside its SECURITY DEFINER transaction.
CREATE OR REPLACE FUNCTION private.oauth_respond_to_review(
  p_investigation_id uuid,p_review_id uuid,p_action text,p_response jsonb,
  p_idempotency_key text,p_request_hash text
)
RETURNS TABLE(api_response jsonb,event_id uuid,sequence_number bigint,replayed boolean)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, private, extensions
AS $fn$
DECLARE
  v_run private.oauth_investigation_runs%ROWTYPE;
  v_stage private.oauth_investigation_stage_runs%ROWTYPE;
  v_has_stage boolean := false;
  v_review_state jsonb;
  v_review jsonb;
  v_reviews jsonb;
  v_new_review jsonb;
  v_event_id uuid;
  v_seq bigint;
  v_api jsonb;
  v_type text;
  v_parent_event_id uuid;
  v_trace_id uuid;
  v_existing private.oauth_investigation_events%ROWTYPE;
  v_event_timestamp timestamptz;
  v_disposition text;
  v_payload jsonb;
  v_pending boolean;
  v_latest_run jsonb;
  v_investigation_status text;
BEGIN
  -- SECURITY DEFINER bypasses table RLS, so enforce workspace capability inside
  -- the existing review RPC as well as at the FastAPI/repository boundary.
  IF NOT EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=p_investigation_id
      AND i.workspace_token_hash =
        CASE
          WHEN current_setting('oauth.capability_scope', true)='workspace'
            AND current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}  IF session_user<>'oauth_api' THEN RAISE EXCEPTION USING ERRCODE='42501',MESSAGE='API role required'; END IF;
  IF p_action IS NULL OR p_action NOT IN ('complete','dismiss') OR p_idempotency_key IS NULL
     OR length(btrim(p_idempotency_key))=0 OR p_request_hash IS NULL OR p_request_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='invalid review response arguments';
  END IF;
  IF (p_action='complete' AND (p_response IS NULL OR jsonb_typeof(p_response)<>'object'))
     OR (p_action='dismiss' AND p_response IS NOT NULL) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='action/response shape invalid';
  END IF;
  -- For complete, FastAPI passes a server-normalized response object. The public client's
  -- raw response is validated against required_input before this function is called; reserved
  -- resolution/decision fields are generated by FastAPI, never trusted from the client.
  IF p_action='complete' AND (
       (SELECT count(*) FROM jsonb_object_keys(p_response)) <> 4
       OR NOT (p_response ?& ARRAY['resolution','decision','submitted_inputs','resolution_summary'])
       OR jsonb_typeof(p_response->'resolution') IS DISTINCT FROM 'string'
       OR p_response->>'resolution' NOT IN ('selected_option','provided_information')
       OR jsonb_typeof(p_response->'decision') IS NULL OR p_response->'decision'='null'::jsonb
       OR jsonb_typeof(p_response->'submitted_inputs') IS DISTINCT FROM 'object'
       OR jsonb_typeof(p_response->'resolution_summary') IS DISTINCT FROM 'string'
       OR length(btrim(p_response->>'resolution_summary'))=0
  ) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='server-normalized review response is invalid';
  END IF;

  -- Find the owning run, then lock it before any stage row (global lock order: run -> stage).
  SELECT r.* INTO v_run
  FROM private.oauth_investigation_runs r
  WHERE r.investigation_id=p_investigation_id
    AND (
      EXISTS (SELECT 1 FROM private.oauth_investigation_stage_runs s,
        jsonb_array_elements(coalesce(s.review_state->'reviews','[]'::jsonb)) q
        WHERE s.run_id=r.id AND q->>'review_id'=p_review_id::text)
      OR EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(r.metadata#>'{review_state,reviews}','[]'::jsonb)) q
        WHERE q->>'review_id'=p_review_id::text)
    )
  ORDER BY r.run_number DESC LIMIT 1;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='P0002',MESSAGE='review not found'; END IF;
  SELECT * INTO v_run FROM private.oauth_investigation_runs WHERE id=v_run.id FOR UPDATE;

  SELECT s.* INTO v_stage
  FROM private.oauth_investigation_stage_runs s,
       jsonb_array_elements(coalesce(s.review_state->'reviews','[]'::jsonb)) q
  WHERE s.run_id=v_run.id AND q->>'review_id'=p_review_id::text
  LIMIT 1;
  v_has_stage := FOUND;
  IF v_has_stage THEN
    SELECT * INTO v_stage FROM private.oauth_investigation_stage_runs WHERE id=v_stage.id FOR UPDATE;
    v_review_state := v_stage.review_state;
  ELSE
    v_review_state := coalesce(v_run.metadata->'review_state','{"reviews":[]}'::jsonb);
  END IF;
  SELECT q INTO v_review FROM jsonb_array_elements(coalesce(v_review_state->'reviews','[]'::jsonb)) q
    WHERE q->>'review_id'=p_review_id::text;
  IF v_review IS NULL THEN RAISE EXCEPTION USING ERRCODE='P0002',MESSAGE='review not found'; END IF;

  SELECT e.* INTO v_existing FROM private.oauth_investigation_events e
    WHERE e.run_id=v_run.id AND e.idempotency_key=p_idempotency_key;
  IF FOUND THEN
    IF v_existing.metadata->>'request_hash' IS DISTINCT FROM p_request_hash THEN
      RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='idempotency key reused with different request';
    END IF;
    api_response:=v_review#>'{metadata,response_idempotency,api_response}';
    IF api_response IS NULL OR api_response='null'::jsonb THEN
      RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='idempotency record exists without saved review response';
    END IF;
    event_id:=v_existing.event_id; sequence_number:=v_existing.sequence_number; replayed:=true;
    RETURN NEXT; RETURN;
  END IF;
  -- A committed same-key replay must remain available even after the worker
  -- advances the run to a terminal state. Check run eligibility only for new writes.
  IF v_run.status NOT IN ('running','needs_review') THEN
    RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='review cannot be resolved outside a running or needs_review run';
  END IF;
  IF v_review->>'status'<>'pending' THEN
    RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='review already resolved by another request';
  END IF;

  IF p_action='complete' THEN
    IF jsonb_typeof(v_review#>'{required_input,inputs}') IS DISTINCT FROM 'array' THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='stored review required_input.inputs is invalid';
    END IF;
    -- The only fully source-demonstrated input widget is single_select. Other input_type
    -- values remain intentionally unsupported until the Phase 1G catalogue is frozen.
    IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_review#>'{required_input,inputs}') i
               WHERE i->>'input_type' IS DISTINCT FROM 'single_select') THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='review input_type is not yet in the frozen validation catalogue';
    END IF;
    IF EXISTS (
      SELECT 1 FROM jsonb_array_elements(v_review#>'{required_input,inputs}') i
      WHERE (coalesce((i->>'required')::boolean,false) AND NOT ((p_response->'submitted_inputs') ? (i->>'input_key')))
         OR ((p_response->'submitted_inputs') ? (i->>'input_key') AND NOT EXISTS (
           SELECT 1 FROM jsonb_array_elements(coalesce(i->'options','[]'::jsonb)) o
           WHERE o->'value' = (p_response->'submitted_inputs')->(i->>'input_key')
         ))
    ) THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='submitted review inputs do not satisfy required_input';
    END IF;
    IF EXISTS (
      SELECT 1 FROM jsonb_object_keys(p_response->'submitted_inputs') AS submitted_key(key)
      WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_review#>'{required_input,inputs}') i WHERE i->>'input_key'=submitted_key.key)
    ) THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='submitted review inputs contain unknown input_key';
    END IF;
    IF jsonb_array_length(v_review#>'{required_input,inputs}')=0 THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='review completion requires at least one input definition';
    ELSIF jsonb_array_length(v_review#>'{required_input,inputs}')=1 THEN
      IF (p_response->'submitted_inputs') ? (v_review#>>'{required_input,inputs,0,input_key}') THEN
        IF p_response->>'resolution'<>'selected_option'
           OR p_response->'decision' IS DISTINCT FROM
             (p_response->'submitted_inputs')->(v_review#>>'{required_input,inputs,0,input_key}') THEN
          RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='single_select decision must equal selected input value';
        END IF;
      ELSIF coalesce((v_review#>>'{required_input,inputs,0,required}')::boolean,false)
         OR p_response->>'resolution'<>'provided_information'
         OR p_response->'decision' IS DISTINCT FROM '{}'::jsonb THEN
        RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='omitted optional single_select must use provided_information with an empty decision';
      END IF;
    ELSIF EXISTS (SELECT 1 FROM jsonb_object_keys(p_response->'submitted_inputs')) THEN
      IF p_response->>'resolution'<>'selected_option'
         OR p_response->'decision' IS DISTINCT FROM p_response->'submitted_inputs' THEN
        RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='multi-input decision must equal submitted_inputs';
      END IF;
    ELSIF p_response->>'resolution'<>'provided_information'
       OR p_response->'decision' IS DISTINCT FROM '{}'::jsonb THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='empty optional inputs must use provided_information with an empty decision';
    END IF;
  END IF;

  SELECT e.event_id,e.trace_id INTO v_parent_event_id,v_trace_id
  FROM private.oauth_investigation_events e
  WHERE e.run_id=v_run.id AND e.event_type='review.required'
    AND e.payload->>'review_id'=p_review_id::text
  ORDER BY e.sequence_number DESC LIMIT 1;
  IF v_parent_event_id IS NULL THEN
    RAISE EXCEPTION USING ERRCODE='P0002',MESSAGE='review.required parent event not found';
  END IF;

  IF p_action='complete' AND coalesce(p_response->>'resolution','provided_information') NOT IN
    ('approved','rejected','provided_information','selected_option','confirmed','other') THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='unsupported review resolution';
  END IF;
  v_event_id:=gen_random_uuid();
  v_event_timestamp:=clock_timestamp();
  v_seq:=v_run.last_event_sequence+1;
  SELECT jsonb_build_object(
      'run_id',r.id,
      'run_number',r.run_number,
      'status',r.status,
      'last_sequence_number',CASE WHEN r.id=v_run.id THEN v_seq ELSE r.last_event_sequence END,
      'started_at',r.started_at,
      'completed_at',r.completed_at
    ),r.status
    INTO v_latest_run,v_investigation_status
  FROM private.oauth_investigation_runs r
  WHERE r.investigation_id=p_investigation_id
  ORDER BY r.run_number DESC
  LIMIT 1;
  IF v_latest_run IS NULL THEN
    RAISE EXCEPTION USING ERRCODE='P0002',MESSAGE='latest investigation run not found';
  END IF;
  v_type:=CASE p_action WHEN 'complete' THEN 'review.completed' ELSE 'review.dismissed' END;
  v_disposition:=CASE WHEN coalesce((v_review#>>'{context,can_continue_without_resolution}')::boolean,false)
    THEN 'continue_with_limitation' ELSE 'await_new_review' END;
  v_api:=jsonb_build_object(
    'investigation_id',p_investigation_id,'review_id',p_review_id,
    'review_state',CASE p_action WHEN 'complete' THEN 'completed' ELSE 'dismissed' END,
    'recorded_at',v_event_timestamp,'event_id',v_event_id,
    'sequence_number',v_seq,
    'investigation_status',v_investigation_status,
    'latest_run',v_latest_run
  );
  v_new_review:=v_review || jsonb_build_object(
    'status',CASE p_action WHEN 'complete' THEN 'completed' ELSE 'dismissed' END,
    'response',p_response,'responded_at',v_event_timestamp,
    'metadata',coalesce(v_review->'metadata','{}'::jsonb) ||
      jsonb_build_object('response_idempotency',jsonb_build_object(
        'accepted_key',p_idempotency_key,'request_hash',p_request_hash,
        'event_id',v_event_id,'api_response',v_api
      ))
  );
  SELECT jsonb_agg(CASE WHEN q->>'review_id'=p_review_id::text THEN v_new_review ELSE q END ORDER BY ord)
    INTO v_reviews
  FROM jsonb_array_elements(coalesce(v_review_state->'reviews','[]'::jsonb)) WITH ORDINALITY a(q,ord);
  v_review_state:=jsonb_set(v_review_state,'{reviews}',coalesce(v_reviews,'[]'::jsonb),true);
  IF v_has_stage THEN
    UPDATE private.oauth_investigation_stage_runs SET review_state=v_review_state,updated_at=clock_timestamp()
      WHERE id=v_stage.id;
  ELSE
    UPDATE private.oauth_investigation_runs SET metadata=jsonb_set(metadata,'{review_state}',v_review_state,true),updated_at=clock_timestamp()
      WHERE id=v_run.id;
  END IF;

  IF p_action='complete' THEN
    v_payload:=jsonb_build_object(
      'review_id',p_review_id,'review_type',v_review->>'review_type',
      'resolution',p_response->>'resolution',
      'decision',p_response->'decision',
      'submitted_inputs',p_response->'submitted_inputs',
      'resolution_summary',p_response->>'resolution_summary',
      'completed_at',v_event_timestamp
    );
  ELSE
    v_payload:=jsonb_build_object(
      'review_id',p_review_id,'dismissal_reason','user_cancelled',
      'dismissal_summary','The review was dismissed without resolving the underlying decision.',
      'execution_disposition',v_disposition,'dismissed_at',v_event_timestamp
    );
  END IF;
  INSERT INTO private.oauth_investigation_events(
    event_id,run_id,stage_run_id,parent_event_id,sequence_number,event_version,event_type,event_timestamp,
    trace_id,producer,payload,artifact_refs,error,metadata,idempotency_key
  ) VALUES (
    v_event_id,v_run.id,CASE WHEN v_has_stage THEN v_stage.id ELSE NULL END,v_parent_event_id,v_seq,
    '1.0',v_type,v_event_timestamp,v_trace_id,
    jsonb_build_object('producer_type','deterministic_service','producer_name','oauth_respond_to_review','producer_version','1.0'),
    v_payload,'[]'::jsonb,NULL,
    jsonb_build_object('idempotency_key',p_idempotency_key,'request_hash',p_request_hash),p_idempotency_key
  );
  UPDATE private.oauth_investigation_runs SET last_event_sequence=v_seq,updated_at=clock_timestamp()
    WHERE id=v_run.id;
  v_api:=v_api || jsonb_build_object('sequence_number',v_seq);

  -- Persist the exact response after sequence allocation for deterministic replay.
  IF v_has_stage THEN
    UPDATE private.oauth_investigation_stage_runs s
    SET review_state=jsonb_set(s.review_state,'{reviews}',(
      SELECT jsonb_agg(CASE WHEN q->>'review_id'=p_review_id::text
        THEN jsonb_set(q,'{metadata,response_idempotency,api_response}',v_api,true) ELSE q END ORDER BY ord)
      FROM jsonb_array_elements(s.review_state->'reviews') WITH ORDINALITY a(q,ord)
    ),true),updated_at=clock_timestamp() WHERE s.id=v_stage.id;
  ELSE
    UPDATE private.oauth_investigation_runs r
    SET metadata=jsonb_set(r.metadata,'{review_state,reviews}',(
      SELECT jsonb_agg(CASE WHEN q->>'review_id'=p_review_id::text
        THEN jsonb_set(q,'{metadata,response_idempotency,api_response}',v_api,true) ELSE q END ORDER BY ord)
      FROM jsonb_array_elements(r.metadata#>'{review_state,reviews}') WITH ORDINALITY a(q,ord)
    ),true),updated_at=clock_timestamp() WHERE r.id=v_run.id;
  END IF;

  -- The database records the accepted response but does not decide that execution may
  -- continue. FastAPI/worker orchestration consumes this marker under the current lease
  -- or through oauth_claim_next_run when the run is paused in needs_review.
  SELECT EXISTS (
    SELECT 1 FROM private.oauth_investigation_stage_runs s,
      jsonb_array_elements(coalesce(s.review_state->'reviews','[]'::jsonb)) q
    WHERE s.run_id=v_run.id AND q->>'status'='pending'
    UNION ALL
    SELECT 1 FROM jsonb_array_elements(coalesce((SELECT r.metadata#>'{review_state,reviews}'
      FROM private.oauth_investigation_runs r WHERE r.id=v_run.id),'[]'::jsonb)) q
      WHERE q->>'status'='pending'
  ) INTO v_pending;
  IF v_pending IS NOT TRUE THEN
    UPDATE private.oauth_investigation_runs SET
      metadata=(metadata-'review_resume_mode') || jsonb_build_object('review_resume_mode',
        CASE p_action WHEN 'complete' THEN 'evaluate_response' ELSE v_disposition END),
      available_at=clock_timestamp(),updated_at=clock_timestamp()
    WHERE id=v_run.id AND status IN ('running','needs_review');
  END IF;

  api_response:=v_api; event_id:=v_event_id; sequence_number:=v_seq; replayed:=false;
  RETURN NEXT;
END
$fn$;

          THEN decode(current_setting('oauth.capability_hash', true),'hex')
        END
  ) THEN
    RAISE EXCEPTION USING ERRCODE='P0002', MESSAGE='review not found';
  END IF;
  IF session_user<>'oauth_api' THEN RAISE EXCEPTION USING ERRCODE='42501',MESSAGE='API role required'; END IF;
  IF p_action IS NULL OR p_action NOT IN ('complete','dismiss') OR p_idempotency_key IS NULL
     OR length(btrim(p_idempotency_key))=0 OR p_request_hash IS NULL OR p_request_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='invalid review response arguments';
  END IF;
  IF (p_action='complete' AND (p_response IS NULL OR jsonb_typeof(p_response)<>'object'))
     OR (p_action='dismiss' AND p_response IS NOT NULL) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='action/response shape invalid';
  END IF;
  -- For complete, FastAPI passes a server-normalized response object. The public client's
  -- raw response is validated against required_input before this function is called; reserved
  -- resolution/decision fields are generated by FastAPI, never trusted from the client.
  IF p_action='complete' AND (
       (SELECT count(*) FROM jsonb_object_keys(p_response)) <> 4
       OR NOT (p_response ?& ARRAY['resolution','decision','submitted_inputs','resolution_summary'])
       OR jsonb_typeof(p_response->'resolution') IS DISTINCT FROM 'string'
       OR p_response->>'resolution' NOT IN ('selected_option','provided_information')
       OR jsonb_typeof(p_response->'decision') IS NULL OR p_response->'decision'='null'::jsonb
       OR jsonb_typeof(p_response->'submitted_inputs') IS DISTINCT FROM 'object'
       OR jsonb_typeof(p_response->'resolution_summary') IS DISTINCT FROM 'string'
       OR length(btrim(p_response->>'resolution_summary'))=0
  ) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='server-normalized review response is invalid';
  END IF;

  -- Find the owning run, then lock it before any stage row (global lock order: run -> stage).
  SELECT r.* INTO v_run
  FROM private.oauth_investigation_runs r
  WHERE r.investigation_id=p_investigation_id
    AND (
      EXISTS (SELECT 1 FROM private.oauth_investigation_stage_runs s,
        jsonb_array_elements(coalesce(s.review_state->'reviews','[]'::jsonb)) q
        WHERE s.run_id=r.id AND q->>'review_id'=p_review_id::text)
      OR EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(r.metadata#>'{review_state,reviews}','[]'::jsonb)) q
        WHERE q->>'review_id'=p_review_id::text)
    )
  ORDER BY r.run_number DESC LIMIT 1;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='P0002',MESSAGE='review not found'; END IF;
  SELECT * INTO v_run FROM private.oauth_investigation_runs WHERE id=v_run.id FOR UPDATE;

  SELECT s.* INTO v_stage
  FROM private.oauth_investigation_stage_runs s,
       jsonb_array_elements(coalesce(s.review_state->'reviews','[]'::jsonb)) q
  WHERE s.run_id=v_run.id AND q->>'review_id'=p_review_id::text
  LIMIT 1;
  v_has_stage := FOUND;
  IF v_has_stage THEN
    SELECT * INTO v_stage FROM private.oauth_investigation_stage_runs WHERE id=v_stage.id FOR UPDATE;
    v_review_state := v_stage.review_state;
  ELSE
    v_review_state := coalesce(v_run.metadata->'review_state','{"reviews":[]}'::jsonb);
  END IF;
  SELECT q INTO v_review FROM jsonb_array_elements(coalesce(v_review_state->'reviews','[]'::jsonb)) q
    WHERE q->>'review_id'=p_review_id::text;
  IF v_review IS NULL THEN RAISE EXCEPTION USING ERRCODE='P0002',MESSAGE='review not found'; END IF;

  SELECT e.* INTO v_existing FROM private.oauth_investigation_events e
    WHERE e.run_id=v_run.id AND e.idempotency_key=p_idempotency_key;
  IF FOUND THEN
    IF v_existing.metadata->>'request_hash' IS DISTINCT FROM p_request_hash THEN
      RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='idempotency key reused with different request';
    END IF;
    api_response:=v_review#>'{metadata,response_idempotency,api_response}';
    IF api_response IS NULL OR api_response='null'::jsonb THEN
      RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='idempotency record exists without saved review response';
    END IF;
    event_id:=v_existing.event_id; sequence_number:=v_existing.sequence_number; replayed:=true;
    RETURN NEXT; RETURN;
  END IF;
  -- A committed same-key replay must remain available even after the worker
  -- advances the run to a terminal state. Check run eligibility only for new writes.
  IF v_run.status NOT IN ('running','needs_review') THEN
    RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='review cannot be resolved outside a running or needs_review run';
  END IF;
  IF v_review->>'status'<>'pending' THEN
    RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='review already resolved by another request';
  END IF;

  IF p_action='complete' THEN
    IF jsonb_typeof(v_review#>'{required_input,inputs}') IS DISTINCT FROM 'array' THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='stored review required_input.inputs is invalid';
    END IF;
    -- The only fully source-demonstrated input widget is single_select. Other input_type
    -- values remain intentionally unsupported until the Phase 1G catalogue is frozen.
    IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_review#>'{required_input,inputs}') i
               WHERE i->>'input_type' IS DISTINCT FROM 'single_select') THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='review input_type is not yet in the frozen validation catalogue';
    END IF;
    IF EXISTS (
      SELECT 1 FROM jsonb_array_elements(v_review#>'{required_input,inputs}') i
      WHERE (coalesce((i->>'required')::boolean,false) AND NOT ((p_response->'submitted_inputs') ? (i->>'input_key')))
         OR ((p_response->'submitted_inputs') ? (i->>'input_key') AND NOT EXISTS (
           SELECT 1 FROM jsonb_array_elements(coalesce(i->'options','[]'::jsonb)) o
           WHERE o->'value' = (p_response->'submitted_inputs')->(i->>'input_key')
         ))
    ) THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='submitted review inputs do not satisfy required_input';
    END IF;
    IF EXISTS (
      SELECT 1 FROM jsonb_object_keys(p_response->'submitted_inputs') AS submitted_key(key)
      WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_review#>'{required_input,inputs}') i WHERE i->>'input_key'=submitted_key.key)
    ) THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='submitted review inputs contain unknown input_key';
    END IF;
    IF jsonb_array_length(v_review#>'{required_input,inputs}')=0 THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='review completion requires at least one input definition';
    ELSIF jsonb_array_length(v_review#>'{required_input,inputs}')=1 THEN
      IF (p_response->'submitted_inputs') ? (v_review#>>'{required_input,inputs,0,input_key}') THEN
        IF p_response->>'resolution'<>'selected_option'
           OR p_response->'decision' IS DISTINCT FROM
             (p_response->'submitted_inputs')->(v_review#>>'{required_input,inputs,0,input_key}') THEN
          RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='single_select decision must equal selected input value';
        END IF;
      ELSIF coalesce((v_review#>>'{required_input,inputs,0,required}')::boolean,false)
         OR p_response->>'resolution'<>'provided_information'
         OR p_response->'decision' IS DISTINCT FROM '{}'::jsonb THEN
        RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='omitted optional single_select must use provided_information with an empty decision';
      END IF;
    ELSIF EXISTS (SELECT 1 FROM jsonb_object_keys(p_response->'submitted_inputs')) THEN
      IF p_response->>'resolution'<>'selected_option'
         OR p_response->'decision' IS DISTINCT FROM p_response->'submitted_inputs' THEN
        RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='multi-input decision must equal submitted_inputs';
      END IF;
    ELSIF p_response->>'resolution'<>'provided_information'
       OR p_response->'decision' IS DISTINCT FROM '{}'::jsonb THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='empty optional inputs must use provided_information with an empty decision';
    END IF;
  END IF;

  SELECT e.event_id,e.trace_id INTO v_parent_event_id,v_trace_id
  FROM private.oauth_investigation_events e
  WHERE e.run_id=v_run.id AND e.event_type='review.required'
    AND e.payload->>'review_id'=p_review_id::text
  ORDER BY e.sequence_number DESC LIMIT 1;
  IF v_parent_event_id IS NULL THEN
    RAISE EXCEPTION USING ERRCODE='P0002',MESSAGE='review.required parent event not found';
  END IF;

  IF p_action='complete' AND coalesce(p_response->>'resolution','provided_information') NOT IN
    ('approved','rejected','provided_information','selected_option','confirmed','other') THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='unsupported review resolution';
  END IF;
  v_event_id:=gen_random_uuid();
  v_event_timestamp:=clock_timestamp();
  v_seq:=v_run.last_event_sequence+1;
  SELECT jsonb_build_object(
      'run_id',r.id,
      'run_number',r.run_number,
      'status',r.status,
      'last_sequence_number',CASE WHEN r.id=v_run.id THEN v_seq ELSE r.last_event_sequence END,
      'started_at',r.started_at,
      'completed_at',r.completed_at
    ),r.status
    INTO v_latest_run,v_investigation_status
  FROM private.oauth_investigation_runs r
  WHERE r.investigation_id=p_investigation_id
  ORDER BY r.run_number DESC
  LIMIT 1;
  IF v_latest_run IS NULL THEN
    RAISE EXCEPTION USING ERRCODE='P0002',MESSAGE='latest investigation run not found';
  END IF;
  v_type:=CASE p_action WHEN 'complete' THEN 'review.completed' ELSE 'review.dismissed' END;
  v_disposition:=CASE WHEN coalesce((v_review#>>'{context,can_continue_without_resolution}')::boolean,false)
    THEN 'continue_with_limitation' ELSE 'await_new_review' END;
  v_api:=jsonb_build_object(
    'investigation_id',p_investigation_id,'review_id',p_review_id,
    'review_state',CASE p_action WHEN 'complete' THEN 'completed' ELSE 'dismissed' END,
    'recorded_at',v_event_timestamp,'event_id',v_event_id,
    'sequence_number',v_seq,
    'investigation_status',v_investigation_status,
    'latest_run',v_latest_run
  );
  v_new_review:=v_review || jsonb_build_object(
    'status',CASE p_action WHEN 'complete' THEN 'completed' ELSE 'dismissed' END,
    'response',p_response,'responded_at',v_event_timestamp,
    'metadata',coalesce(v_review->'metadata','{}'::jsonb) ||
      jsonb_build_object('response_idempotency',jsonb_build_object(
        'accepted_key',p_idempotency_key,'request_hash',p_request_hash,
        'event_id',v_event_id,'api_response',v_api
      ))
  );
  SELECT jsonb_agg(CASE WHEN q->>'review_id'=p_review_id::text THEN v_new_review ELSE q END ORDER BY ord)
    INTO v_reviews
  FROM jsonb_array_elements(coalesce(v_review_state->'reviews','[]'::jsonb)) WITH ORDINALITY a(q,ord);
  v_review_state:=jsonb_set(v_review_state,'{reviews}',coalesce(v_reviews,'[]'::jsonb),true);
  IF v_has_stage THEN
    UPDATE private.oauth_investigation_stage_runs SET review_state=v_review_state,updated_at=clock_timestamp()
      WHERE id=v_stage.id;
  ELSE
    UPDATE private.oauth_investigation_runs SET metadata=jsonb_set(metadata,'{review_state}',v_review_state,true),updated_at=clock_timestamp()
      WHERE id=v_run.id;
  END IF;

  IF p_action='complete' THEN
    v_payload:=jsonb_build_object(
      'review_id',p_review_id,'review_type',v_review->>'review_type',
      'resolution',p_response->>'resolution',
      'decision',p_response->'decision',
      'submitted_inputs',p_response->'submitted_inputs',
      'resolution_summary',p_response->>'resolution_summary',
      'completed_at',v_event_timestamp
    );
  ELSE
    v_payload:=jsonb_build_object(
      'review_id',p_review_id,'dismissal_reason','user_cancelled',
      'dismissal_summary','The review was dismissed without resolving the underlying decision.',
      'execution_disposition',v_disposition,'dismissed_at',v_event_timestamp
    );
  END IF;
  INSERT INTO private.oauth_investigation_events(
    event_id,run_id,stage_run_id,parent_event_id,sequence_number,event_version,event_type,event_timestamp,
    trace_id,producer,payload,artifact_refs,error,metadata,idempotency_key
  ) VALUES (
    v_event_id,v_run.id,CASE WHEN v_has_stage THEN v_stage.id ELSE NULL END,v_parent_event_id,v_seq,
    '1.0',v_type,v_event_timestamp,v_trace_id,
    jsonb_build_object('producer_type','deterministic_service','producer_name','oauth_respond_to_review','producer_version','1.0'),
    v_payload,'[]'::jsonb,NULL,
    jsonb_build_object('idempotency_key',p_idempotency_key,'request_hash',p_request_hash),p_idempotency_key
  );
  UPDATE private.oauth_investigation_runs SET last_event_sequence=v_seq,updated_at=clock_timestamp()
    WHERE id=v_run.id;
  v_api:=v_api || jsonb_build_object('sequence_number',v_seq);

  -- Persist the exact response after sequence allocation for deterministic replay.
  IF v_has_stage THEN
    UPDATE private.oauth_investigation_stage_runs s
    SET review_state=jsonb_set(s.review_state,'{reviews}',(
      SELECT jsonb_agg(CASE WHEN q->>'review_id'=p_review_id::text
        THEN jsonb_set(q,'{metadata,response_idempotency,api_response}',v_api,true) ELSE q END ORDER BY ord)
      FROM jsonb_array_elements(s.review_state->'reviews') WITH ORDINALITY a(q,ord)
    ),true),updated_at=clock_timestamp() WHERE s.id=v_stage.id;
  ELSE
    UPDATE private.oauth_investigation_runs r
    SET metadata=jsonb_set(r.metadata,'{review_state,reviews}',(
      SELECT jsonb_agg(CASE WHEN q->>'review_id'=p_review_id::text
        THEN jsonb_set(q,'{metadata,response_idempotency,api_response}',v_api,true) ELSE q END ORDER BY ord)
      FROM jsonb_array_elements(r.metadata#>'{review_state,reviews}') WITH ORDINALITY a(q,ord)
    ),true),updated_at=clock_timestamp() WHERE r.id=v_run.id;
  END IF;

  -- The database records the accepted response but does not decide that execution may
  -- continue. FastAPI/worker orchestration consumes this marker under the current lease
  -- or through oauth_claim_next_run when the run is paused in needs_review.
  SELECT EXISTS (
    SELECT 1 FROM private.oauth_investigation_stage_runs s,
      jsonb_array_elements(coalesce(s.review_state->'reviews','[]'::jsonb)) q
    WHERE s.run_id=v_run.id AND q->>'status'='pending'
    UNION ALL
    SELECT 1 FROM jsonb_array_elements(coalesce((SELECT r.metadata#>'{review_state,reviews}'
      FROM private.oauth_investigation_runs r WHERE r.id=v_run.id),'[]'::jsonb)) q
      WHERE q->>'status'='pending'
  ) INTO v_pending;
  IF v_pending IS NOT TRUE THEN
    UPDATE private.oauth_investigation_runs SET
      metadata=(metadata-'review_resume_mode') || jsonb_build_object('review_resume_mode',
        CASE p_action WHEN 'complete' THEN 'evaluate_response' ELSE v_disposition END),
      available_at=clock_timestamp(),updated_at=clock_timestamp()
    WHERE id=v_run.id AND status IN ('running','needs_review');
  END IF;

  api_response:=v_api; event_id:=v_event_id; sequence_number:=v_seq; replayed:=false;
  RETURN NEXT;
END
$fn$;


COMMIT;
