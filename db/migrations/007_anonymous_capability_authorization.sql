-- Migration 007: anonymous capability authorization.
-- Candidate only. Validate in disposable PostgreSQL 17 CI before any shared deployment.
BEGIN;

-- Temporary migration-owner permissions: allow the migration executor to
-- transfer the two capability views to their least-privilege owner. Restore
-- the existing membership options and remove schema CREATE before commit.
GRANT CREATE ON SCHEMA private TO oauth_function_owner;
GRANT oauth_function_owner TO postgres WITH SET TRUE;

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

-- Revert both temporary permissions inside this transaction.
GRANT oauth_function_owner TO postgres WITH SET FALSE;
REVOKE CREATE ON SCHEMA private FROM oauth_function_owner;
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
-- Migration 003 granted table-level SELECT, which would also cover columns added
-- later. Revoke that broad privilege and restore only the investigation fields
-- required by the frozen API repositories and API 1 idempotency replay.
REVOKE SELECT ON private.oauth_investigations FROM oauth_api;
GRANT SELECT (
  id, application_id, submitted_input, submitted_url, scenario_input,
  create_idempotency_key, create_request_hash, create_response_json,
  created_at, updated_at
) ON private.oauth_investigations TO oauth_api;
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
  IF session_user<>'oauth_api' THEN RAISE EXCEPTION USING ERRCODE='42501',MESSAGE='API role required'; END IF;
  -- SECURITY DEFINER bypasses table RLS, so enforce workspace capability inside
  -- the existing review RPC as well as at the FastAPI/repository boundary.
  IF NOT EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=p_investigation_id
      AND i.workspace_token_hash =
        CASE
          WHEN current_setting('oauth.capability_scope', true)='workspace'
            AND current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
          THEN decode(current_setting('oauth.capability_hash', true),'hex')
        END
  ) THEN
    RAISE EXCEPTION USING ERRCODE='P0002', MESSAGE='review not found';
  END IF;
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


-- Preserve the existing API 1 event RPC signature while enforcing workspace scope.
CREATE OR REPLACE FUNCTION private.oauth_append_event(
  p_event jsonb,p_worker_id text DEFAULT NULL,p_lease_generation bigint DEFAULT NULL,
  p_lease_capability text DEFAULT NULL
)
RETURNS TABLE(event_id uuid,run_id uuid,sequence_number bigint,event_type text,replayed boolean)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, private, extensions
AS $fn$
DECLARE        v_run_id uuid; v_stage_id uuid; v_event_id uuid; v_key text; v_hash text;
       v_existing private.oauth_investigation_events%ROWTYPE; v_parent private.oauth_investigation_events%ROWTYPE; v_run private.oauth_investigation_runs%ROWTYPE;
       v_type text; v_seq bigint; v_payload jsonb; v_event jsonb; v_required text[];
BEGIN
  IF p_event IS NULL OR jsonb_typeof(p_event)<>'object' THEN
    RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='event envelope must be a JSON object';
  END IF;
  IF (SELECT count(*) FROM jsonb_object_keys(p_event))<>14 THEN
    RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='event envelope must contain exactly 14 fields';
  END IF;
  IF NOT (p_event ?& ARRAY['event_id','event_version','event_type','event_timestamp','run_id','trace_id',
    'stage_run_id','parent_event_id','sequence_number','producer','payload','artifact_refs','error','metadata']) THEN
    RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='event envelope fields are incomplete';
  END IF;
  v_run_id:=(p_event->>'run_id')::uuid; v_stage_id:=nullif(p_event->>'stage_run_id','')::uuid;
  v_event_id:=(p_event->>'event_id')::uuid; v_type:=p_event->>'event_type'; v_payload:=p_event->'payload';
  v_key:=p_event#>>'{metadata,idempotency_key}';
  IF v_key IS NULL OR length(btrim(v_key))=0 THEN RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='metadata.idempotency_key required'; END IF;
  IF jsonb_typeof(p_event->'producer')<>'object' OR jsonb_typeof(p_event->'payload')<>'object'
     OR jsonb_typeof(p_event->'artifact_refs')<>'array' OR jsonb_typeof(p_event->'metadata')<>'object' THEN
    RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='invalid event envelope JSON types';
  END IF;
  IF (SELECT count(*) FROM jsonb_object_keys(p_event->'producer'))<>3
     OR NOT ((p_event->'producer') ?& ARRAY['producer_type','producer_name','producer_version'])
     OR EXISTS (SELECT 1 FROM jsonb_each(p_event->'producer') e WHERE jsonb_typeof(e.value)<>'string' OR length(btrim(e.value#>>'{}'))=0)
     OR p_event#>>'{producer,producer_type}' NOT IN ('orchestrator','ai_agent','deterministic_service','browser_automation') THEN
    RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='producer must contain exactly the three approved fields and an approved producer_type';
  END IF;
  IF EXISTS (
    SELECT 1 FROM jsonb_array_elements(p_event->'artifact_refs') a
    WHERE jsonb_typeof(a) IS DISTINCT FROM 'object'
       OR jsonb_typeof(a->'artifact_id') IS DISTINCT FROM 'string'
       OR length(btrim(a->>'artifact_id'))=0
       OR (a->>'artifact_id') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
       OR jsonb_typeof(a->'artifact_type') IS DISTINCT FROM 'string'
       OR length(btrim(a->>'artifact_type'))=0
       OR (a ? 'schema_version' AND jsonb_typeof(a->'schema_version') IS DISTINCT FROM 'string')
       OR (a ? 'relationship' AND a->>'relationship' NOT IN ('input','output','related'))
  ) THEN
    RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='artifact_refs entries must contain non-empty artifact_id and artifact_type strings';
  END IF;
  IF p_event->'error' <> 'null'::jsonb AND (
       jsonb_typeof(p_event->'error') IS DISTINCT FROM 'object'
       OR NOT ((p_event->'error') ?& ARRAY['error_id','error_code','error_category','message','retryable',
          'retry_after_seconds','http_status','failed_component','details'])
       OR jsonb_typeof(p_event#>'{error,error_id}') IS DISTINCT FROM 'string'
       OR (p_event#>>'{error,error_id}') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
       OR jsonb_typeof(p_event#>'{error,error_code}') IS DISTINCT FROM 'string'
       OR length(btrim(p_event#>>'{error,error_code}'))=0
       OR jsonb_typeof(p_event#>'{error,error_category}') IS DISTINCT FROM 'string'
       OR p_event#>>'{error,error_category}' NOT IN ('input_validation_error','application_resolution_error',
          'source_discovery_error','source_retrieval_error','managed_auth_lookup_error','evidence_extraction_error',
          'agent_execution_error','browser_execution_error','rate_limit_error','provider_unavailable',
          'schema_validation_error','database_error','internal_error')
       OR jsonb_typeof(p_event#>'{error,message}') IS DISTINCT FROM 'string'
       OR length(btrim(p_event#>>'{error,message}'))=0
       OR jsonb_typeof(p_event#>'{error,retryable}') IS DISTINCT FROM 'boolean'
       OR (jsonb_typeof(p_event#>'{error,retry_after_seconds}') NOT IN ('number','null'))
       OR (CASE WHEN jsonb_typeof(p_event#>'{error,retry_after_seconds}')='number'
            THEN (p_event#>>'{error,retry_after_seconds}')::numeric<0 ELSE false END)
       OR (jsonb_typeof(p_event#>'{error,http_status}') NOT IN ('number','null'))
       OR (CASE WHEN jsonb_typeof(p_event#>'{error,http_status}')='number' THEN
            ((p_event#>>'{error,http_status}')::numeric<>trunc((p_event#>>'{error,http_status}')::numeric)
             OR (p_event#>>'{error,http_status}')::numeric NOT BETWEEN 100 AND 599)
          ELSE false END)
       OR (jsonb_typeof(p_event#>'{error,failed_component}') NOT IN ('string','null'))
       OR jsonb_typeof(p_event#>'{error,details}') IS DISTINCT FROM 'object'
  ) THEN
    RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='error object violates the approved Phase 1E.6 error contract';
  END IF;
  IF v_type IN ('stage.failed','component.failed','investigation.error') AND p_event->'error'='null'::jsonb THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='technical failure events require the Phase 1E.6 error envelope';
  END IF;
  -- The caller must pass sequence_number=1 as a transport sentinel. This value is
  -- never persisted as authoritative ordering; the transaction below allocates v_seq.
  IF jsonb_typeof(p_event->'event_timestamp')<>'string' OR length(btrim(p_event->>'event_timestamp'))=0
     OR jsonb_typeof(p_event->'event_version')<>'string' OR length(btrim(p_event->>'event_version'))=0
     OR jsonb_typeof(p_event->'trace_id')<>'string' OR jsonb_typeof(p_event->'event_id')<>'string'
     OR jsonb_typeof(p_event->'run_id')<>'string' OR jsonb_typeof(p_event->'sequence_number')<>'number'
     OR (CASE WHEN jsonb_typeof(p_event->'sequence_number')='number'
          THEN ((p_event->>'sequence_number')::numeric<>1)
          ELSE true END) THEN
    RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='invalid event envelope scalar types';
  END IF;

  -- Phase 1I.6.1.3 approved baseline:
  -- * sequence_number in the incoming persistence envelope is transport sentinel 1 only;
  --   oauth_append_event ignores it and allocates the persisted per-run sequence atomically.
  -- * For the 20 event types without complete recovered source payload schemas, do not
  --   enforce candidate-only event-specific required keys. Envelope and independently
  --   source-grounded invariants remain enforced.
  -- * The remaining required-field entries are source-grounded partial contracts and
  --   frozen lifecycle/review/retry requirements; they are not a claim that every nested
  --   object schema is complete.
  v_required := CASE v_type
    WHEN 'investigation.created' THEN ARRAY[]::text[]::text[]
    WHEN 'investigation.started' THEN ARRAY[]::text[]
    WHEN 'investigation.needs_review' THEN ARRAY[]::text[]
    WHEN 'investigation.completed' THEN ARRAY[]::text[]
    WHEN 'investigation.partial' THEN ARRAY[]::text[]
    WHEN 'investigation.failed' THEN ARRAY[]::text[]
    WHEN 'investigation.cancelled' THEN ARRAY[]::text[]
    WHEN 'stage.started' THEN ARRAY['stage_name','attempt_number','execution_reason','started_at']
    WHEN 'stage.completed' THEN ARRAY['stage_name','attempt_number','stage_status','started_at','completed_at','duration_ms']
    WHEN 'stage.needs_review' THEN ARRAY['stage_name','attempt_number','stage_status','review_reason','description','required_action','execution_can_continue']
    WHEN 'stage.blocked' THEN ARRAY['stage_name','attempt_number','stage_status','blocking_reason','description']
    WHEN 'stage.failed' THEN ARRAY['stage_name','attempt_number','stage_status','failure_reason','failed_at','retry_eligible']
    WHEN 'stage.skipped' THEN ARRAY['stage_name','stage_status','skip_reason','description']
    WHEN 'component.started' THEN ARRAY['component_execution_id','component_type','component_name','component_version','attempt_number','execution_reason','started_at']
    WHEN 'component.completed' THEN ARRAY['component_execution_id','component_type','component_name','attempt_number','execution_status','started_at','completed_at','duration_ms']
    WHEN 'component.failed' THEN ARRAY['component_execution_id','component_type','component_name','attempt_number','execution_status','started_at','failed_at','duration_ms','failure_category','retry_eligible']
    WHEN 'source.discovered' THEN ARRAY['source_key','url','authority','relevance']
    WHEN 'source.retrieved' THEN ARRAY['source_key','url','retrieval_status','http_status','content_type']
    WHEN 'source.partially_retrieved' THEN ARRAY[]::text[]
    WHEN 'source.inaccessible' THEN ARRAY[]::text[]
    WHEN 'source.failed' THEN ARRAY[]::text[]
    WHEN 'evidence.claim_created' THEN ARRAY['claim_key','claim_text','evidence_level','confidence']
    WHEN 'evidence.claim_updated' THEN ARRAY[]::text[]
    WHEN 'evidence.claim_conflict_detected' THEN ARRAY[]::text[]
    WHEN 'test.started' THEN ARRAY[]::text[]
    WHEN 'test.completed' THEN ARRAY['test_id','test_name','execution_status','duration_ms','result']
    WHEN 'test.failed' THEN ARRAY[]::text[]
    WHEN 'test.skipped' THEN ARRAY[]::text[]
    WHEN 'artifact.created' THEN ARRAY[]::text[]
    WHEN 'artifact.validated' THEN ARRAY[]::text[]
    WHEN 'artifact.rejected' THEN ARRAY[]::text[]
    WHEN 'review.required' THEN ARRAY['review_id','review_type','reason_code','title','description','requested_action','required_inputs','blocking_scope','can_continue_without_resolution','created_at']
    WHEN 'review.completed' THEN ARRAY['review_id','review_type','resolution','decision','submitted_inputs','resolution_summary','completed_at']
    WHEN 'review.dismissed' THEN ARRAY['review_id','dismissal_reason','dismissal_summary','execution_disposition','dismissed_at']
    WHEN 'investigation.warning' THEN ARRAY[]::text[]::text[]
    WHEN 'investigation.error' THEN ARRAY[]::text[]::text[]
    WHEN 'execution.retry_scheduled' THEN ARRAY['retry_target','attempt_number','next_attempt_number','retry_reason','scheduled_at','scheduled_for','delay_seconds','maximum_attempts']
    WHEN 'execution.retry_started' THEN ARRAY['retry_target','attempt_number','started_at','retry_reason']
    ELSE NULL
  END;
  IF v_required IS NULL OR NOT (p_event->'payload' ?& v_required) THEN
    RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='event payload is missing required event-specific fields';
  END IF;
  IF EXISTS (SELECT 1 FROM unnest(v_required) k WHERE p_event->'payload'->k='null'::jsonb) THEN
    RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='event payload contains null for a required field';
  END IF;

  -- Source-grounded payload type/enum checks. Candidate-only field requirements remain
  -- provisional until the complete source matrix is explicitly frozen.
  IF v_type LIKE 'stage.%' THEN
    IF (v_payload ? 'stage_name' AND v_payload->>'stage_name' NOT IN
      ('application_resolution','documentation_discovery','managed_oauth_lookup','evidence_extraction','test_planning','browser_execution','guide_composition','guide_validation','guide_publication'))
      OR (v_payload ? 'attempt_number' AND (jsonb_typeof(v_payload->'attempt_number')<>'number' OR (v_payload->>'attempt_number')::numeric<1 OR (v_payload->>'attempt_number')::numeric<>trunc((v_payload->>'attempt_number')::numeric)))
      OR (v_payload ? 'execution_reason' AND v_payload->>'execution_reason' NOT IN ('initial','retry','resume','manual_rerun'))
      OR (v_payload ? 'execution_can_continue' AND jsonb_typeof(v_payload->'execution_can_continue')<>'boolean')
      OR (v_payload ? 'retry_eligible' AND jsonb_typeof(v_payload->'retry_eligible')<>'boolean')
      OR (v_payload ? 'duration_ms' AND (jsonb_typeof(v_payload->'duration_ms')<>'number' OR (v_payload->>'duration_ms')::numeric<0 OR (v_payload->>'duration_ms')::numeric<>trunc((v_payload->>'duration_ms')::numeric)))
      OR (v_payload ? 'blocked_by_stage' AND v_payload->>'blocked_by_stage' NOT IN
      ('application_resolution','documentation_discovery','managed_oauth_lookup','evidence_extraction','test_planning','browser_execution','guide_composition','guide_validation','guide_publication')) THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='stage payload violates frozen StageName/attempt/status field contract';
    END IF;
  END IF;
  IF v_type LIKE 'component.%' THEN
    IF (v_payload ? 'component_type' AND v_payload->>'component_type' NOT IN ('ai_agent','deterministic_service'))
      OR (v_payload ? 'attempt_number' AND (jsonb_typeof(v_payload->'attempt_number')<>'number' OR (v_payload->>'attempt_number')::numeric<1 OR (v_payload->>'attempt_number')::numeric<>trunc((v_payload->>'attempt_number')::numeric)))
      OR (v_payload ? 'execution_reason' AND v_payload->>'execution_reason' NOT IN ('initial','retry','resume','manual_rerun'))
      OR (v_payload ? 'retry_eligible' AND jsonb_typeof(v_payload->'retry_eligible')<>'boolean')
      OR (v_payload ? 'duration_ms' AND (jsonb_typeof(v_payload->'duration_ms')<>'number' OR (v_payload->>'duration_ms')::numeric<0 OR (v_payload->>'duration_ms')::numeric<>trunc((v_payload->>'duration_ms')::numeric))) THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='component payload violates frozen component execution contract';
    END IF;
    IF (v_type='component.completed' AND v_payload->>'execution_status'<>'completed')
      OR (v_type='component.failed' AND v_payload->>'execution_status'<>'failed') THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='component execution_status does not match event type';
    END IF;
    -- Phase 1I.6.1.3: component_version is mandatory on component.started.
    -- Terminal events may omit it; when present, it must match the linked start event.
    IF v_type IN ('component.completed','component.failed') AND v_payload ? 'component_version' THEN
      IF jsonb_typeof(v_payload->'component_version') IS DISTINCT FROM 'string'
         OR length(btrim(v_payload->>'component_version'))=0
         OR NOT EXISTS (
           SELECT 1 FROM private.oauth_investigation_events started
           WHERE started.run_id=v_run_id
             AND started.event_id=(p_event->>'parent_event_id')::uuid
             AND started.event_type='component.started'
             AND started.payload->>'component_execution_id'=v_payload->>'component_execution_id'
             AND started.payload->>'component_version'=v_payload->>'component_version'
         ) THEN
        RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='terminal component_version must match linked component.started event';
      END IF;
    END IF;
  END IF;
  IF v_type='source.discovered' AND v_payload->>'authority' NOT IN ('official','third_party','community','unknown') THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='source authority is outside the Phase 1C enum';
  END IF;
  IF v_type='source.retrieved' AND v_payload->>'retrieval_status'<>'retrieved' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='source.retrieved must carry retrieval_status=retrieved';
  END IF;
  IF v_payload ? 'retrieval_status' AND v_payload->>'retrieval_status' NOT IN ('discovered','retrieved','partially_retrieved','inaccessible','failed','invalid') THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='retrieval_status is outside the Phase 1C enum';
  END IF;
  IF v_type='evidence.claim_created' AND (v_payload->>'evidence_level' NOT IN ('confirmed_through_testing','official_documentation','inferred','unknown')
      OR v_payload->>'confidence' NOT IN ('high','medium','low')) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='evidence claim fields violate Phase 1C enums';
  END IF;
  IF v_type='evidence.claim_updated' AND v_payload->>'verification' NOT IN ('verified','not_verified','partially_verified','conflicting','not_applicable') THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='evidence verification is outside the Phase 1C enum';
  END IF;
  IF v_type='test.completed' AND v_payload->>'execution_status'<>'completed' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='test.completed execution_status must equal completed';
  END IF;
  IF v_type='review.required' AND jsonb_typeof(v_payload->'required_inputs')='array' AND EXISTS (
    SELECT 1 FROM jsonb_array_elements(v_payload->'required_inputs') ri
    GROUP BY ri->>'input_key' HAVING count(*)>1
  ) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='review.required input_key values must be unique';
  END IF;
  IF v_type IN ('review.completed','review.dismissed') AND session_user='oauth_worker' THEN
    RAISE EXCEPTION USING ERRCODE='42501',MESSAGE='review response events must use oauth_respond_to_review';
  END IF;
  IF v_type IN ('execution.retry_scheduled','execution.retry_started') THEN
    IF jsonb_typeof(v_payload->'retry_target') IS DISTINCT FROM 'object'
       OR jsonb_typeof(v_payload#>'{retry_target,target_type}') IS DISTINCT FROM 'string'
       OR v_payload#>>'{retry_target,target_type}' NOT IN ('component','stage') THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='retry_target must identify component or stage';
    END IF;
    IF v_type='execution.retry_scheduled' AND v_payload#>>'{retry_target,target_type}'='component'
       AND (jsonb_typeof(v_payload#>'{retry_target,component_execution_id}') IS DISTINCT FROM 'string'
         OR (v_payload#>>'{retry_target,component_execution_id}') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
         OR jsonb_typeof(v_payload#>'{retry_target,component_name}') IS DISTINCT FROM 'string'
         OR jsonb_typeof(v_payload#>'{retry_target,stage_run_id}') IS DISTINCT FROM 'string'
         OR (v_payload#>>'{retry_target,stage_run_id}') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$') THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='component retry_target requires valid component_execution_id, component_name and stage_run_id';
    END IF;
    IF v_type='execution.retry_scheduled' AND v_payload#>>'{retry_target,target_type}'='stage'
       AND (jsonb_typeof(v_payload#>'{retry_target,stage_run_id}') IS DISTINCT FROM 'string'
         OR (v_payload#>>'{retry_target,stage_run_id}') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$') THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='stage retry_scheduled target requires a valid failed stage_run_id';
    END IF;
    IF v_type='execution.retry_started' AND v_payload#>>'{retry_target,target_type}'='component'
       AND (jsonb_typeof(v_payload#>'{retry_target,previous_component_execution_id}') IS DISTINCT FROM 'string'
         OR jsonb_typeof(v_payload#>'{retry_target,new_component_execution_id}') IS DISTINCT FROM 'string'
         OR jsonb_typeof(v_payload#>'{retry_target,stage_run_id}') IS DISTINCT FROM 'string'
         OR (v_payload#>>'{retry_target,previous_component_execution_id}') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
         OR (v_payload#>>'{retry_target,new_component_execution_id}') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
         OR (v_payload#>>'{retry_target,stage_run_id}') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$') THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='component retry_started target requires valid previous/new component IDs and stage_run_id';
    END IF;
    IF v_type='execution.retry_started' AND v_payload#>>'{retry_target,target_type}'='stage'
       AND (jsonb_typeof(v_payload#>'{retry_target,previous_stage_run_id}') IS DISTINCT FROM 'string'
         OR jsonb_typeof(v_payload#>'{retry_target,new_stage_run_id}') IS DISTINCT FROM 'string'
         OR (v_payload#>>'{retry_target,previous_stage_run_id}') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
         OR (v_payload#>>'{retry_target,new_stage_run_id}') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$') THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='stage retry_started target requires valid previous/new stage_run_id';
    END IF;
  END IF;
  IF v_type='execution.retry_scheduled' AND (
       jsonb_typeof(v_payload->'attempt_number') IS DISTINCT FROM 'number'
       OR jsonb_typeof(v_payload->'next_attempt_number') IS DISTINCT FROM 'number'
       OR jsonb_typeof(v_payload->'maximum_attempts') IS DISTINCT FROM 'number'
       OR jsonb_typeof(v_payload->'delay_seconds') IS DISTINCT FROM 'number'
       OR (v_payload->>'attempt_number')::numeric<1
       OR (v_payload->>'next_attempt_number')::numeric <= (v_payload->>'attempt_number')::numeric
       OR (v_payload->>'maximum_attempts')::numeric < (v_payload->>'next_attempt_number')::numeric
       OR (v_payload->>'delay_seconds')::numeric<0
       OR (v_payload->>'attempt_number')::numeric<>trunc((v_payload->>'attempt_number')::numeric)
       OR (v_payload->>'next_attempt_number')::numeric<>trunc((v_payload->>'next_attempt_number')::numeric)
       OR (v_payload->>'maximum_attempts')::numeric<>trunc((v_payload->>'maximum_attempts')::numeric)
       OR (v_payload->>'delay_seconds')::numeric<>trunc((v_payload->>'delay_seconds')::numeric)
       OR jsonb_typeof(v_payload->'scheduled_at') IS DISTINCT FROM 'string'
       OR jsonb_typeof(v_payload->'scheduled_for') IS DISTINCT FROM 'string'
  ) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='retry schedule numeric/timestamp fields are invalid'; END IF;
  IF v_type='execution.retry_started' AND (
       jsonb_typeof(v_payload->'attempt_number') IS DISTINCT FROM 'number'
       OR (v_payload->>'attempt_number')::numeric<2
       OR (v_payload->>'attempt_number')::numeric<>trunc((v_payload->>'attempt_number')::numeric)
       OR jsonb_typeof(v_payload->'started_at') IS DISTINCT FROM 'string'
  ) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='retry started attempt/timestamp fields are invalid'; END IF;
  IF v_type='investigation.started' AND v_payload->>'execution_mode' NOT IN ('initial','resume','retry') THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='investigation execution_mode is invalid';
  END IF;
  IF (v_type LIKE 'source.%' OR v_type LIKE 'evidence.%' OR v_type LIKE 'test.%') AND v_stage_id IS NULL THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='source/evidence/test events require stage_run_id for domain projection';
  END IF;
  IF v_type IN ('source.partially_retrieved','source.inaccessible','source.failed')
     AND v_payload->>'source_record_id' !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='source_record_id must be UUID';
  END IF;
  IF v_type IN ('artifact.created','artifact.validated','artifact.rejected')
     AND v_payload->>'artifact_id' !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='artifact_id must be UUID';
  END IF;
  IF v_type='evidence.claim_updated' AND v_payload->>'claim_id' !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='evidence.claim_updated claim_id must be UUID';
  END IF;
  IF v_type='evidence.claim_conflict_detected' AND (v_payload->>'claim_id' !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
      OR jsonb_typeof(v_payload->'conflicting_claim_refs')<>'array'
      OR EXISTS (SELECT 1 FROM jsonb_array_elements(v_payload->'conflicting_claim_refs') cr
        WHERE jsonb_typeof(cr) IS DISTINCT FROM 'string' OR cr#>>'{}' !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$')) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='evidence conflict claim identity/references invalid';
  END IF;
  IF v_type LIKE 'test.%' AND v_payload->>'test_id' !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='test_id must be UUID';
  END IF;

  SELECT * INTO v_run FROM private.oauth_investigation_runs WHERE id=v_run_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='P0002', MESSAGE='run not found'; END IF;

  IF session_user='oauth_worker' THEN
    IF v_type='investigation.created' OR v_type IN ('review.completed','review.dismissed') THEN
      RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='event type must use its dedicated API/database path';
    END IF;
    IF p_worker_id IS NULL OR p_lease_generation IS NULL OR p_lease_capability IS NULL
       OR p_lease_capability !~ '^[0-9a-f]{64}$' OR v_run.status<>'running' OR v_run.worker_id<>p_worker_id
       OR v_run.lease_generation<>p_lease_generation OR v_run.lease_expires_at IS NULL OR v_run.lease_expires_at<=clock_timestamp()
       OR v_run.metadata->>'lease_capability_sha256' IS NULL OR v_run.metadata->>'lease_capability_sha256' <>
         encode(extensions.digest(convert_to(p_lease_capability,'UTF8'),'sha256'),'hex') THEN
      RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='worker lease invalid';
    END IF;
  ELSIF session_user='oauth_api' THEN
    -- This SECURITY DEFINER RPC may only append the initial event for a run
    -- belonging to the authenticated anonymous workspace.
    IF NOT EXISTS (
      SELECT 1 FROM private.oauth_investigations i
      WHERE i.id=v_run.investigation_id
        AND i.workspace_token_hash =
          CASE
            WHEN current_setting('oauth.capability_scope', true)='workspace'
              AND current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
            THEN decode(current_setting('oauth.capability_hash', true),'hex')
          END
    ) THEN
      RAISE EXCEPTION USING ERRCODE='P0002', MESSAGE='investigation not found';
    END IF;
    IF v_type <> 'investigation.created' THEN
      RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='API cannot append this event type';
    END IF;
  ELSE
    RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='caller role not permitted';
  END IF;

  SELECT e.* INTO v_existing FROM private.oauth_investigation_events e
  WHERE e.run_id=v_run_id AND e.idempotency_key=v_key;
  -- Sequence is excluded from the logical-content hash. event_id and event_timestamp
  -- remain included: a replay must reuse the original values, not regenerate them.
  v_event:=p_event - 'sequence_number';
  v_hash:=encode(extensions.digest(convert_to(v_event::text,'UTF8'),'sha256'),'hex');
  IF FOUND THEN
    IF v_existing.metadata->>'request_hash' IS DISTINCT FROM v_hash THEN
      RAISE EXCEPTION USING ERRCODE='P0001', MESSAGE='idempotency key reused with different event content';
    END IF;
    event_id:=v_existing.event_id; run_id:=v_run_id; sequence_number:=v_existing.sequence_number;
    event_type:=v_existing.event_type; replayed:=true; RETURN NEXT; RETURN;
  END IF;

  IF nullif(p_event->>'parent_event_id','') IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM private.oauth_investigation_events e
    WHERE e.run_id=v_run_id AND e.event_id=(p_event->>'parent_event_id')::uuid
  ) THEN RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='parent event must exist in same run'; END IF;
  IF v_type IN ('stage.completed','stage.failed','stage.needs_review','component.completed','component.failed',
                'execution.retry_scheduled','execution.retry_started') AND nullif(p_event->>'parent_event_id','') IS NULL THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='event requires its causal parent_event_id';
  END IF;
  IF nullif(p_event->>'parent_event_id','') IS NOT NULL THEN
    SELECT * INTO v_parent FROM private.oauth_investigation_events e
      WHERE e.run_id=v_run_id AND e.event_id=(p_event->>'parent_event_id')::uuid;
    IF v_type='stage.needs_review' AND (v_parent.event_type<>'review.required' OR v_parent.stage_run_id IS DISTINCT FROM v_stage_id) THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='stage.needs_review parent must be its stage-associated review.required';
    END IF;
    IF v_type IN ('stage.completed','stage.failed') AND
       (v_parent.event_type<>'stage.started' OR v_parent.stage_run_id IS DISTINCT FROM v_stage_id
        OR v_parent.payload->>'stage_name' IS DISTINCT FROM v_payload->>'stage_name'
        OR v_parent.payload->>'attempt_number' IS DISTINCT FROM v_payload->>'attempt_number') THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='stage terminal event parent must be matching stage.started';
    END IF;
    IF v_type IN ('component.completed','component.failed') AND
       (v_parent.event_type<>'component.started' OR v_parent.stage_run_id IS DISTINCT FROM v_stage_id
        OR v_parent.payload->>'component_execution_id' IS DISTINCT FROM v_payload->>'component_execution_id') THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='component terminal event parent must be matching component.started';
    END IF;
    IF v_type='execution.retry_scheduled' AND
       ((v_payload#>>'{retry_target,target_type}'='component' AND
          (v_parent.event_type<>'component.failed' OR v_parent.stage_run_id IS DISTINCT FROM (v_payload#>>'{retry_target,stage_run_id}')::uuid
           OR v_parent.payload->>'component_execution_id' IS DISTINCT FROM v_payload#>>'{retry_target,component_execution_id}'))
        OR (v_payload#>>'{retry_target,target_type}'='stage' AND
          (v_parent.event_type<>'stage.failed' OR v_parent.stage_run_id IS DISTINCT FROM (v_payload#>>'{retry_target,stage_run_id}')::uuid))) THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='retry_scheduled parent must be the matching failure event';
    END IF;
    IF v_type='execution.retry_started' AND (v_parent.event_type<>'execution.retry_scheduled'
       OR v_parent.payload#>>'{retry_target,target_type}' IS DISTINCT FROM v_payload#>>'{retry_target,target_type}'
       OR v_parent.payload->>'next_attempt_number' IS DISTINCT FROM v_payload->>'attempt_number'
       OR v_parent.payload->>'retry_reason' IS DISTINCT FROM v_payload->>'retry_reason'
       OR (v_payload#>>'{retry_target,target_type}'='component' AND
          v_payload#>>'{retry_target,previous_component_execution_id}'=v_payload#>>'{retry_target,new_component_execution_id}')
       OR (v_payload#>>'{retry_target,target_type}'='stage' AND
          v_payload#>>'{retry_target,previous_stage_run_id}'=v_payload#>>'{retry_target,new_stage_run_id}')
       OR (v_payload#>>'{retry_target,target_type}'='component' AND
          (v_parent.payload#>>'{retry_target,component_execution_id}' IS DISTINCT FROM v_payload#>>'{retry_target,previous_component_execution_id}'
           OR v_parent.payload#>>'{retry_target,stage_run_id}' IS DISTINCT FROM v_payload#>>'{retry_target,stage_run_id}'))
       OR (v_payload#>>'{retry_target,target_type}'='stage' AND
          v_parent.payload#>>'{retry_target,stage_run_id}' IS DISTINCT FROM v_payload#>>'{retry_target,previous_stage_run_id}')) THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='retry_started must match its scheduled target, attempt and reason';
    END IF;
  END IF;
  IF v_stage_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM private.oauth_investigation_stage_runs s WHERE s.run_id=v_run_id AND s.id=v_stage_id
  ) THEN RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='stage_run_id does not belong to run'; END IF;

  v_seq:=v_run.last_event_sequence+1;
  v_payload:=p_event->'payload';
  INSERT INTO private.oauth_investigation_events(
    event_id,run_id,stage_run_id,parent_event_id,sequence_number,event_version,event_type,
    event_timestamp,trace_id,producer,payload,artifact_refs,error,metadata,idempotency_key
  ) VALUES (
    v_event_id,v_run_id,v_stage_id,nullif(p_event->>'parent_event_id','')::uuid,v_seq,
    p_event->>'event_version',v_type,(p_event->>'event_timestamp')::timestamptz,
    (p_event->>'trace_id')::uuid,p_event->'producer',v_payload,p_event->'artifact_refs',
    CASE WHEN p_event->'error'='null'::jsonb THEN NULL ELSE p_event->'error' END,(p_event->'metadata')||jsonb_build_object('request_hash',v_hash),v_key
  );
  UPDATE private.oauth_investigation_runs SET last_event_sequence=v_seq,updated_at=clock_timestamp()
  WHERE id=v_run_id;

  -- Source/evidence/test rows are written by the FastAPI repository in this same PostgreSQL
  -- transaction. The repository first locks the current fenced run row, checks for an existing
  -- idempotency key, and only when absent writes the domain row before calling this function.
  -- The run lock prevents a competing writer from racing that check. If this function returns
  -- replayed unexpectedly after a domain write, the repository must raise and roll back.
  -- The test_runs INSERT grant includes id so test_id in the event is the same row identity.
  -- Lifecycle projections. Running stage is represented by started_at and NULL status.
  IF v_type='investigation.started' THEN
    UPDATE private.oauth_investigation_runs SET status='running',started_at=coalesce(started_at,clock_timestamp())
    WHERE id=v_run_id;
  ELSIF v_type='investigation.needs_review' THEN
    -- Do not erase review_resume_mode here: a response may race this lifecycle event
    -- after review.required is committed. The review.required projection clears stale
    -- markers; a newer accepted response marker must survive this status transition.
    UPDATE private.oauth_investigation_runs SET status='needs_review',
      metadata=metadata-'lease_capability_sha256',worker_id=NULL,lease_expires_at=NULL,heartbeat_at=NULL,
      updated_at=clock_timestamp() WHERE id=v_run_id;
  ELSIF v_type='investigation.completed' THEN
    UPDATE private.oauth_investigation_runs SET status='completed',completed_at=clock_timestamp(),
      metadata=metadata-'lease_capability_sha256'-'review_resume_mode',worker_id=NULL,lease_expires_at=NULL,heartbeat_at=NULL WHERE id=v_run_id;
  ELSIF v_type='investigation.partial' THEN
    UPDATE private.oauth_investigation_runs SET status='partial',completed_at=clock_timestamp(),
      metadata=metadata-'lease_capability_sha256'-'review_resume_mode',worker_id=NULL,lease_expires_at=NULL,heartbeat_at=NULL WHERE id=v_run_id;
  ELSIF v_type='investigation.failed' THEN
    UPDATE private.oauth_investigation_runs SET status='failed',completed_at=clock_timestamp(),
      metadata=metadata-'lease_capability_sha256'-'review_resume_mode',worker_id=NULL,lease_expires_at=NULL,heartbeat_at=NULL WHERE id=v_run_id;
  ELSIF v_type='investigation.cancelled' THEN
    UPDATE private.oauth_investigation_runs SET status='cancelled',completed_at=clock_timestamp(),
      metadata=metadata-'lease_capability_sha256'-'review_resume_mode',worker_id=NULL,lease_expires_at=NULL,heartbeat_at=NULL WHERE id=v_run_id;
  ELSIF v_type='investigation.error' THEN
    UPDATE private.oauth_investigation_runs SET last_error=p_event->'error',updated_at=clock_timestamp()
      WHERE id=v_run_id;
  ELSIF v_type='investigation.warning' THEN
    UPDATE private.oauth_investigation_runs SET metadata=metadata || jsonb_build_object(
      'last_warning',v_payload,'last_warning_at',clock_timestamp()),updated_at=clock_timestamp()
      WHERE id=v_run_id;
  ELSIF v_type IN ('execution.retry_scheduled','execution.retry_started') THEN
    UPDATE private.oauth_investigation_runs SET metadata=metadata || jsonb_build_object(
      'retry_history',coalesce(metadata->'retry_history','[]'::jsonb) || jsonb_build_array(
        jsonb_build_object('event_type',v_type,'event_id',v_event_id,'payload',v_payload)
      )),updated_at=clock_timestamp()
      WHERE id=v_run_id;
  ELSIF v_type='review.required' THEN
    IF jsonb_typeof(v_payload->'review_id')<>'string' OR (v_payload->>'review_id') !~*
         '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
       OR jsonb_typeof(v_payload->'review_type')<>'string' OR v_payload->>'review_type' NOT IN
         ('application_identity','scenario_clarification','evidence_conflict','missing_information','browser_intervention','safety_confirmation','other')
       OR jsonb_typeof(v_payload->'reason_code')<>'string' OR length(btrim(v_payload->>'reason_code'))=0
       OR jsonb_typeof(v_payload->'title')<>'string' OR length(btrim(v_payload->>'title'))=0
       OR jsonb_typeof(v_payload->'description')<>'string' OR length(btrim(v_payload->>'description'))=0
       OR jsonb_typeof(v_payload->'requested_action')<>'string' OR length(btrim(v_payload->>'requested_action'))=0
       OR jsonb_typeof(v_payload->'blocking_scope')<>'string'
       OR v_payload->>'blocking_scope' NOT IN ('component','stage','investigation','none')
       OR jsonb_typeof(v_payload->'required_inputs')<>'array'
       OR jsonb_typeof(v_payload->'can_continue_without_resolution')<>'boolean'
       OR jsonb_typeof(v_payload->'created_at')<>'string'
       OR (CASE WHEN jsonb_typeof(v_payload->'created_at')='string' THEN NOT ((v_payload->>'created_at') ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T') ELSE true END)
       OR (CASE WHEN jsonb_typeof(v_payload->'required_inputs')='array' THEN EXISTS (
         SELECT 1 FROM jsonb_array_elements(v_payload->'required_inputs') ri
         WHERE jsonb_typeof(ri) IS DISTINCT FROM 'object'
           OR jsonb_typeof(ri->'input_key') IS DISTINCT FROM 'string' OR length(btrim(ri->>'input_key'))=0
           OR jsonb_typeof(ri->'input_type') IS DISTINCT FROM 'string' OR length(btrim(ri->>'input_type'))=0
           OR jsonb_typeof(ri->'label') IS DISTINCT FROM 'string' OR length(btrim(ri->>'label'))=0
           OR jsonb_typeof(ri->'required') IS DISTINCT FROM 'boolean'
           OR ri->>'input_type' IS DISTINCT FROM 'single_select'
           OR jsonb_typeof(ri->'options') IS DISTINCT FROM 'array'
           OR (ri->>'input_type'='single_select' AND CASE
                WHEN jsonb_typeof(ri->'options')='array' THEN jsonb_array_length(ri->'options')=0
                ELSE true END)
           OR EXISTS (
             SELECT 1 FROM jsonb_array_elements(
               CASE WHEN jsonb_typeof(ri->'options')='array' THEN ri->'options' ELSE '[]'::jsonb END
             ) op
             WHERE jsonb_typeof(op) IS DISTINCT FROM 'object' OR jsonb_typeof(op->'value') IS DISTINCT FROM 'string'
               OR jsonb_typeof(op->'label') IS DISTINCT FROM 'string' OR length(btrim(op->>'label'))=0
           )
       ) ELSE false END) THEN
      RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='review.required payload violates approved review contract';
    END IF;
    IF (v_payload->>'blocking_scope' IN ('component','stage') AND v_stage_id IS NULL)
       OR (v_payload->>'blocking_scope'='investigation' AND v_stage_id IS NOT NULL) THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='review blocking_scope and stage_run_id association conflict';
    END IF;
    IF EXISTS (
      SELECT 1 FROM private.oauth_investigation_stage_runs s,
        jsonb_array_elements(coalesce(s.review_state->'reviews','[]'::jsonb)) q
      WHERE s.run_id=v_run_id AND q->>'review_id'=v_payload->>'review_id'
      UNION ALL
      SELECT 1 FROM jsonb_array_elements(coalesce(v_run.metadata#>'{review_state,reviews}','[]'::jsonb)) q
      WHERE q->>'review_id'=v_payload->>'review_id'
    ) THEN RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='review_id already exists in this investigation run'; END IF;
    IF v_stage_id IS NOT NULL THEN
      IF EXISTS (SELECT 1 FROM private.oauth_investigation_stage_runs s,
        jsonb_array_elements(coalesce(s.review_state->'reviews','[]'::jsonb)) q
        WHERE s.id=v_stage_id AND s.run_id=v_run_id AND q->>'review_id'=v_payload->>'review_id') THEN
        RAISE EXCEPTION USING ERRCODE='P0001', MESSAGE='review_id already exists in this stage run';
      END IF;
      UPDATE private.oauth_investigation_stage_runs s SET
        review_state=jsonb_set(coalesce(s.review_state,'{"reviews":[]}'::jsonb),'{reviews}',
          coalesce(s.review_state->'reviews','[]'::jsonb) || jsonb_build_array(jsonb_build_object(
            'review_id',v_payload->>'review_id','review_type',v_payload->>'review_type',
            'status','pending','title',v_payload->>'title','prompt',v_payload->>'description',
            'context',jsonb_build_object('reason_code',v_payload->>'reason_code',
              'requested_action',v_payload->>'requested_action','blocking_scope',v_payload->>'blocking_scope',
              'can_continue_without_resolution',(v_payload->>'can_continue_without_resolution')::boolean,
              'related_artifact_refs',p_event->'artifact_refs'),
            'required_input',jsonb_build_object('inputs',v_payload->'required_inputs'),'response',NULL,
            'created_at',v_payload->'created_at','responded_at',NULL,'metadata','{}'::jsonb)),true),
        updated_at=clock_timestamp() WHERE s.id=v_stage_id AND s.run_id=v_run_id;
      IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='P0002',MESSAGE='review stage run not found in run'; END IF;
      UPDATE private.oauth_investigation_runs SET metadata=metadata-'review_resume_mode',updated_at=clock_timestamp()
        WHERE id=v_run_id;
    ELSE
      IF EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(v_run.metadata#>'{review_state,reviews}','[]'::jsonb)) q
                 WHERE q->>'review_id'=v_payload->>'review_id') THEN
        RAISE EXCEPTION USING ERRCODE='P0001', MESSAGE='review_id already exists in investigation run';
      END IF;
      UPDATE private.oauth_investigation_runs r SET metadata=jsonb_set(
        (coalesce(r.metadata,'{}'::jsonb)-'review_resume_mode'),'{review_state}',
        jsonb_set(coalesce(r.metadata->'review_state','{"reviews":[]}'::jsonb),'{reviews}',
          coalesce(r.metadata#>'{review_state,reviews}','[]'::jsonb) || jsonb_build_array(jsonb_build_object(
            'review_id',v_payload->>'review_id','review_type',v_payload->>'review_type',
            'status','pending','title',v_payload->>'title','prompt',v_payload->>'description',
            'context',jsonb_build_object('reason_code',v_payload->>'reason_code',
              'requested_action',v_payload->>'requested_action','blocking_scope',v_payload->>'blocking_scope',
              'can_continue_without_resolution',(v_payload->>'can_continue_without_resolution')::boolean,
              'related_artifact_refs',p_event->'artifact_refs'),
            'required_input',jsonb_build_object('inputs',v_payload->'required_inputs'),'response',NULL,
            'created_at',v_payload->'created_at','responded_at',NULL,'metadata','{}'::jsonb)),true),true),
        updated_at=clock_timestamp() WHERE r.id=v_run_id;
    END IF;
  ELSIF v_type LIKE 'component.%' THEN
    IF v_stage_id IS NULL OR v_payload->>'component_execution_id' IS NULL THEN
      RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='component event requires stage_run_id and component_execution_id';
    END IF;
    IF v_type='component.started' THEN
      IF EXISTS (SELECT 1 FROM private.oauth_investigation_stage_runs s,
        jsonb_array_elements(s.component_executions) c
        WHERE s.id=v_stage_id AND c->>'component_execution_id'=v_payload->>'component_execution_id') THEN
        RAISE EXCEPTION USING ERRCODE='P0001', MESSAGE='component_execution_id already exists';
      END IF;
      UPDATE private.oauth_investigation_stage_runs s
      SET component_executions=s.component_executions || jsonb_build_array(v_payload || jsonb_build_object('event_status','started')),
          updated_at=clock_timestamp()
      WHERE s.id=v_stage_id AND s.run_id=v_run_id;
    ELSE
      IF NOT EXISTS (
        SELECT 1 FROM private.oauth_investigation_stage_runs s,
             jsonb_array_elements(s.component_executions) c
        WHERE s.id=v_stage_id AND s.run_id=v_run_id
          AND c->>'component_execution_id'=v_payload->>'component_execution_id'
          AND c->>'event_status'='started'
      ) THEN RAISE EXCEPTION USING ERRCODE='P0002', MESSAGE='active component execution not found'; END IF;
      UPDATE private.oauth_investigation_stage_runs s SET
        component_executions=(
          SELECT jsonb_agg(CASE WHEN c->>'component_execution_id'=v_payload->>'component_execution_id'
            THEN c || v_payload || jsonb_build_object('event_status',CASE v_type WHEN 'component.completed' THEN 'completed' ELSE 'failed' END)
            ELSE c END ORDER BY ord)
          FROM jsonb_array_elements(s.component_executions) WITH ORDINALITY a(c,ord)
        ), updated_at=clock_timestamp()
      WHERE s.id=v_stage_id AND s.run_id=v_run_id;
    END IF;
  ELSIF v_type LIKE 'artifact.%' THEN
    IF v_stage_id IS NULL OR v_payload->>'artifact_id' IS NULL THEN
      RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='artifact event requires stage_run_id and artifact_id';
    END IF;
    IF v_type='artifact.created' THEN
      IF EXISTS (SELECT 1 FROM private.oauth_investigation_stage_runs s,
        jsonb_array_elements(s.artifacts) a
        WHERE s.id=v_stage_id AND a->>'artifact_id'=v_payload->>'artifact_id') THEN
        RAISE EXCEPTION USING ERRCODE='P0001', MESSAGE='artifact_id already exists';
      END IF;
      UPDATE private.oauth_investigation_stage_runs s      SET artifacts=s.artifacts || jsonb_build_array(v_payload || jsonb_build_object('artifact_status','created')),
          updated_at=clock_timestamp()
      WHERE s.id=v_stage_id AND s.run_id=v_run_id;
    ELSE
      IF NOT EXISTS (
        SELECT 1 FROM private.oauth_investigation_stage_runs s,
             jsonb_array_elements(s.artifacts) a
        WHERE s.id=v_stage_id AND s.run_id=v_run_id AND a->>'artifact_id'=v_payload->>'artifact_id'
          AND a->>'artifact_status'='created'
      ) THEN RAISE EXCEPTION USING ERRCODE='P0002', MESSAGE='created artifact not found'; END IF;
      UPDATE private.oauth_investigation_stage_runs s SET
        artifacts=(
          SELECT jsonb_agg(CASE WHEN a->>'artifact_id'=v_payload->>'artifact_id'
            THEN a || v_payload || jsonb_build_object('artifact_status',CASE v_type WHEN 'artifact.validated' THEN 'validated' ELSE 'rejected' END)
            ELSE a END)
          FROM jsonb_array_elements(s.artifacts) a
        ), updated_at=clock_timestamp()
      WHERE s.id=v_stage_id AND s.run_id=v_run_id;
    END IF;
  ELSIF v_type LIKE 'stage.%' THEN
    IF v_stage_id IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='stage event requires stage_run_id'; END IF;
    IF EXISTS (
      SELECT 1 FROM private.oauth_investigation_stage_runs old_stage
      JOIN private.oauth_investigation_stage_runs current_stage
        ON current_stage.run_id=old_stage.run_id AND current_stage.stage_name=old_stage.stage_name
      WHERE old_stage.id=v_stage_id AND current_stage.attempt_number>old_stage.attempt_number
    ) THEN
      RAISE EXCEPTION USING ERRCODE='P0001', MESSAGE='older stage attempt cannot update current projection';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM private.oauth_investigation_stage_runs s
      WHERE s.id=v_stage_id AND s.run_id=v_run_id AND s.stage_name=v_payload->>'stage_name'
        AND (NOT (v_payload ? 'attempt_number') OR s.attempt_number=(v_payload->>'attempt_number')::integer)) THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='stage_name/attempt_number does not match referenced stage_run_id';
    END IF;
    IF v_type='stage.started' THEN
      IF EXISTS (SELECT 1 FROM private.oauth_investigation_stage_runs s
                 WHERE s.id=v_stage_id AND s.run_id=v_run_id AND (s.status IS NOT NULL OR s.started_at IS NOT NULL)) THEN
        RAISE EXCEPTION USING ERRCODE='P0001', MESSAGE='stage attempt already started or terminal; create a new stage_run_id';
      END IF;
      UPDATE private.oauth_investigation_stage_runs s SET started_at=coalesce(s.started_at,clock_timestamp()),status=NULL,
        completed_at=NULL,updated_at=clock_timestamp() WHERE s.id=v_stage_id AND s.run_id=v_run_id;
      UPDATE private.oauth_investigation_runs SET metadata=metadata-'review_resume_mode',updated_at=clock_timestamp()
        WHERE id=v_run_id;
    ELSE
      IF NOT EXISTS (SELECT 1 FROM private.oauth_investigation_stage_runs s
        WHERE s.id=v_stage_id AND s.run_id=v_run_id
          AND s.stage_name=v_payload->>'stage_name'
          AND (NOT (v_payload ? 'attempt_number') OR s.attempt_number=(v_payload->>'attempt_number')::integer)
          AND (s.started_at IS NOT NULL OR v_type='stage.skipped') AND s.status IS NULL) THEN
        RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='stage terminal event does not match a started, non-terminal stage attempt';
      END IF;
      IF v_payload->>'stage_status' IS DISTINCT FROM (CASE v_type
        WHEN 'stage.completed' THEN 'completed' WHEN 'stage.needs_review' THEN 'needs_review'
        WHEN 'stage.blocked' THEN 'blocked' WHEN 'stage.failed' THEN 'failed' WHEN 'stage.skipped' THEN 'skipped' END) THEN
        RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='stage_status does not match terminal event type';
      END IF;
      UPDATE private.oauth_investigation_stage_runs s SET
        status=CASE v_type WHEN 'stage.completed' THEN 'completed' WHEN 'stage.needs_review' THEN 'needs_review'
          WHEN 'stage.blocked' THEN 'blocked' WHEN 'stage.failed' THEN 'failed' WHEN 'stage.skipped' THEN 'skipped' END,
        completed_at=clock_timestamp(),
        error=CASE WHEN v_type='stage.failed' AND p_event->'error' <> 'null'::jsonb THEN p_event->'error' ELSE error END,
        updated_at=clock_timestamp()
      WHERE s.id=v_stage_id AND s.run_id=v_run_id;
    END IF;
  END IF;

  event_id:=v_event_id; run_id:=v_run_id; sequence_number:=v_seq; event_type:=v_type; replayed:=false;
  RETURN NEXT;
END
$fn$;

COMMIT;
