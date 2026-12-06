-- OAUTH ASSIGNMENT — MIGRATION 003
-- Review candidate. NOT EXECUTED.
-- Target: existing Supabase PostgreSQL project, private schema.
-- Scope: exactly 9 oauth_ tables and exactly 5 private.oauth_ functions.
-- No changes to non-oauth objects. No extension installation.
--
-- Preconditions verified read-only on 2026-12-06:
--   private schema exists; pgcrypto 1.3 is installed in extensions;
--   extensions.digest(bytea,text), extensions.gen_random_bytes(int) exist;
--   OAuth roles/tables/functions/policies do not yet exist.
--
-- IMPORTANT REVIEW ITEMS:
-- 1) This migration creates LOGIN roles without passwords. Provision credentials
--    separately through the approved secret-management path before connecting.
-- 2) Full nested guide validation and required_input review validation are enforced
--    by FastAPI/Pydantic. SQL enforces critical structural, ownership and reference
--    invariants; PostgreSQL does not execute the external JSON Schema. Root schema rejects extra keys.
-- 3) Event domain rows (sources, evidence, tests) are repository writes in the
--    same transaction as oauth_append_event, as approved. The function projects
--    run/stage lifecycle and does not pretend to be a generic domain-write gateway.
-- 4) RLS policies are intentionally public-read for oauth_api, matching the
--    approved public prototype/history model. Do not use sensitive submissions.
-- 5) No updated_at triggers: repository statements set updated_at explicitly.
-- 6) Reviews are stored in stage-run review_state when stage_run_id is non-NULL;
--    investigation-level reviews (stage_run_id NULL) are stored in run metadata.review_state.
--    oauth_api reads only that JSONB field through a narrowly scoped owner-rights view.
--
-- Run only after independent SQL review, on the intended project, using a
-- privileged migration connection. The DDL is wrapped in one transaction.
-- PostgreSQL functions below never COMMIT; the application controls runtime transactions.

BEGIN;

-- Fail closed if the expected namespace/extension state changed since preflight.
DO $preflight$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname='private') THEN
    RAISE EXCEPTION 'Expected schema private is missing';
  END IF;
  IF to_regprocedure('extensions.digest(bytea,text)') IS NULL
     OR to_regprocedure('extensions.gen_random_bytes(integer)') IS NULL THEN
    RAISE EXCEPTION 'Expected pgcrypto functions are unavailable in schema extensions';
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname='private' AND c.relname LIKE 'oauth_%'
  ) OR EXISTS (
    SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='private' AND p.proname LIKE 'oauth_%'
  ) THEN
    RAISE EXCEPTION 'OAuth table/function object collision detected; aborting';
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_roles WHERE rolname IN
      ('oauth_api','oauth_worker','oauth_function_owner')
  ) THEN
    RAISE EXCEPTION 'An OAuth role already exists; reconcile manually before migration';
  END IF;
END
$preflight$;

CREATE ROLE oauth_api LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE oauth_worker LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE oauth_function_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

-- Ownership transfer requires the migration principal to be able to SET ROLE to the new owner.
DO $owner_preflight$
DECLARE v_session_role text := current_user;
BEGIN
  BEGIN
    EXECUTE format('GRANT oauth_function_owner TO %I', v_session_role);
  EXCEPTION WHEN insufficient_privilege THEN
    RAISE EXCEPTION 'Migration principal % cannot grant/assume oauth_function_owner; aborting before object creation', v_session_role;
  END;
  IF NOT pg_has_role(v_session_role, 'oauth_function_owner', 'MEMBER') THEN
    RAISE EXCEPTION 'Migration principal cannot SET ROLE oauth_function_owner';
  END IF;
END
$owner_preflight$;

GRANT USAGE ON SCHEMA private TO oauth_api, oauth_worker, oauth_function_owner;
GRANT CREATE ON SCHEMA private TO oauth_function_owner;
GRANT USAGE ON SCHEMA extensions TO oauth_worker, oauth_function_owner;
GRANT EXECUTE ON FUNCTION extensions.digest(bytea,text) TO oauth_worker;

-- 1. Canonical applications
CREATE TABLE private.oauth_applications (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  canonical_name text NOT NULL,
  normalized_name text NOT NULL,
  identity_key text NOT NULL UNIQUE,
  canonical_domain text,
  website_url text,
  developer_url text,
  composio_toolkit_slug text,
  aliases jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(aliases)='array'),
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metadata)='object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (length(btrim(canonical_name)) > 0),
  CHECK (length(btrim(normalized_name)) > 0),
  CHECK (length(btrim(identity_key)) > 0)
);
CREATE INDEX oauth_applications_normalized_name_idx ON private.oauth_applications(normalized_name);

-- 2. Investigations
CREATE TABLE private.oauth_investigations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  application_id uuid REFERENCES private.oauth_applications(id) ON DELETE RESTRICT,
  submitted_input text NOT NULL,
  submitted_url text,
  scenario_input jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(scenario_input)='object'),
  create_idempotency_key text,
  create_request_hash text,
  create_response_json jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (length(btrim(submitted_input)) > 0),
  CHECK ((create_idempotency_key IS NULL AND create_request_hash IS NULL AND create_response_json IS NULL)
      OR (length(btrim(create_idempotency_key)) > 0 AND create_request_hash IS NOT NULL AND create_response_json IS NOT NULL))
);
CREATE INDEX oauth_investigations_created_idx ON private.oauth_investigations(created_at DESC);
CREATE INDEX oauth_investigations_application_idx ON private.oauth_investigations(application_id) WHERE application_id IS NOT NULL;
CREATE UNIQUE INDEX oauth_investigations_create_idem_uq
  ON private.oauth_investigations(create_idempotency_key)
  WHERE create_idempotency_key IS NOT NULL;

-- 3. Investigation runs
CREATE TABLE private.oauth_investigation_runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  investigation_id uuid NOT NULL REFERENCES private.oauth_investigations(id) ON DELETE RESTRICT,
  run_number integer NOT NULL CHECK (run_number > 0),
  execution_mode text NOT NULL CHECK (execution_mode IN ('initial','resume','retry')),
  status text NOT NULL CHECK (status IN ('queued','running','needs_review','completed','partial','failed','cancelled')),
  available_at timestamptz NOT NULL DEFAULT now(),
  attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
  claim_count integer NOT NULL DEFAULT 0 CHECK (claim_count >= 0),
  worker_id text,
  lease_expires_at timestamptz,
  heartbeat_at timestamptz,
  lease_generation bigint NOT NULL DEFAULT 0 CHECK (lease_generation >= 0),
  last_event_sequence bigint NOT NULL DEFAULT 0 CHECK (last_event_sequence >= 0),
  idempotency_key text,
  request_hash text,
  response_json jsonb,
  started_at timestamptz,
  completed_at timestamptz,
  last_error jsonb,
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metadata)='object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (investigation_id, run_number),
  UNIQUE (investigation_id, id),
  CHECK ((idempotency_key IS NULL AND request_hash IS NULL AND response_json IS NULL)
      OR (length(btrim(idempotency_key)) > 0 AND request_hash IS NOT NULL AND response_json IS NOT NULL)),
  CHECK (status <> 'running' OR (worker_id IS NOT NULL AND lease_expires_at IS NOT NULL AND heartbeat_at IS NOT NULL)),
  CHECK (status = 'running' OR (worker_id IS NULL AND lease_expires_at IS NULL AND heartbeat_at IS NULL))
);
CREATE UNIQUE INDEX oauth_runs_idem_uq ON private.oauth_investigation_runs(investigation_id,idempotency_key)
  WHERE idempotency_key IS NOT NULL;
CREATE UNIQUE INDEX oauth_runs_one_active_uq ON private.oauth_investigation_runs(investigation_id)
  WHERE status IN ('queued','running','needs_review');
CREATE INDEX oauth_runs_queue_idx ON private.oauth_investigation_runs(available_at,created_at)
  WHERE status='queued' OR (status='needs_review' AND metadata ? 'review_resume_mode');
CREATE INDEX oauth_runs_lease_idx ON private.oauth_investigation_runs(lease_expires_at)
  WHERE status='running';
CREATE INDEX oauth_runs_investigation_status_idx ON private.oauth_investigation_runs(investigation_id,status);
CREATE INDEX oauth_runs_latest_idx ON private.oauth_investigation_runs(investigation_id,run_number DESC);

-- 4. Stage runs. NULL status means not yet terminal; running is represented by started_at.
CREATE TABLE private.oauth_investigation_stage_runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  run_id uuid NOT NULL REFERENCES private.oauth_investigation_runs(id) ON DELETE RESTRICT,
  stage_name text NOT NULL CHECK (stage_name IN (
    'application_resolution','documentation_discovery','managed_oauth_lookup',
    'evidence_extraction','test_planning','browser_execution',
    'guide_composition','guide_validation','guide_publication'
  )),
  attempt_number integer NOT NULL CHECK (attempt_number > 0),
  status text CHECK (status IS NULL OR status IN ('completed','needs_review','blocked','failed','skipped')),
  input_json jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(input_json)='object'),
  output_json jsonb CHECK (output_json IS NULL OR jsonb_typeof(output_json)='object'),
  component_executions jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(component_executions)='array'),
  artifacts jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(artifacts)='array'),
  review_state jsonb NOT NULL DEFAULT '{"reviews":[]}'::jsonb CHECK (jsonb_typeof(review_state)='object'),
  error jsonb,
  started_at timestamptz,
  completed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (run_id,stage_name,attempt_number),
  UNIQUE (run_id,id),
  CHECK ((status IS NULL AND completed_at IS NULL) OR (status IS NOT NULL AND completed_at IS NOT NULL))
);
CREATE INDEX oauth_stage_runs_run_idx ON private.oauth_investigation_stage_runs(run_id,created_at);

-- 5. Append-only events. Persisted events always have an idempotency key.
CREATE TABLE private.oauth_investigation_events (
  event_id uuid NOT NULL DEFAULT gen_random_uuid(),
  run_id uuid NOT NULL REFERENCES private.oauth_investigation_runs(id) ON DELETE RESTRICT,
  stage_run_id uuid,
  parent_event_id uuid,
  sequence_number bigint NOT NULL CHECK (sequence_number > 0),
  event_version text NOT NULL,
  event_type text NOT NULL CHECK (event_type IN (
    'investigation.created','investigation.started','investigation.needs_review',
    'investigation.completed','investigation.partial','investigation.failed','investigation.cancelled',
    'stage.started','stage.completed','stage.needs_review','stage.blocked','stage.failed','stage.skipped',
    'component.started','component.completed','component.failed',
    'source.discovered','source.retrieved','source.partially_retrieved','source.inaccessible','source.failed',
    'evidence.claim_created','evidence.claim_updated','evidence.claim_conflict_detected',
    'test.started','test.completed','test.failed','test.skipped',
    'artifact.created','artifact.validated','artifact.rejected',
    'review.required','review.completed','review.dismissed',
    'investigation.warning','investigation.error','execution.retry_scheduled','execution.retry_started'
  )),
  event_timestamp timestamptz NOT NULL DEFAULT now(),
  trace_id uuid NOT NULL,
  producer jsonb NOT NULL CHECK (jsonb_typeof(producer)='object'),
  payload jsonb NOT NULL CHECK (jsonb_typeof(payload)='object'),
  artifact_refs jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(artifact_refs)='array'),
  error jsonb CHECK (error IS NULL OR jsonb_typeof(error)='object'),
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metadata)='object'),
  idempotency_key text NOT NULL CHECK (length(btrim(idempotency_key)) > 0),
  PRIMARY KEY (run_id,event_id),
  UNIQUE (run_id,sequence_number),
  UNIQUE (run_id,idempotency_key),
  FOREIGN KEY (run_id,stage_run_id) REFERENCES private.oauth_investigation_stage_runs(run_id,id) ON DELETE RESTRICT,
  FOREIGN KEY (run_id,parent_event_id) REFERENCES private.oauth_investigation_events(run_id,event_id) ON DELETE RESTRICT,
  CHECK (metadata ? 'idempotency_key'),
  CHECK (metadata->>'idempotency_key'=idempotency_key)
);
CREATE UNIQUE INDEX oauth_events_event_id_uq ON private.oauth_investigation_events(event_id);
CREATE INDEX oauth_events_run_stage_idx ON private.oauth_investigation_events(run_id,stage_run_id);

-- 6. Guide sources
CREATE TABLE private.oauth_guide_sources (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  investigation_id uuid NOT NULL REFERENCES private.oauth_investigations(id) ON DELETE RESTRICT,
  run_id uuid NOT NULL REFERENCES private.oauth_investigation_runs(id) ON DELETE RESTRICT,
  stage_run_id uuid,
  source_url text NOT NULL,
  canonical_url text,
  title text,
  source_authority text NOT NULL CHECK (source_authority IN ('official','third_party','community','unknown')),
  retrieval_status text NOT NULL CHECK (retrieval_status IN ('discovered','retrieved','partially_retrieved','inaccessible','failed','invalid')),
  http_status integer,
  retrieved_at timestamptz,
  content_hash text,
  content_excerpt text,
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metadata)='object'),
  FOREIGN KEY (run_id,stage_run_id) REFERENCES private.oauth_investigation_stage_runs(run_id,id) ON DELETE RESTRICT
);
CREATE INDEX oauth_sources_investigation_run_idx ON private.oauth_guide_sources(investigation_id,run_id);
CREATE INDEX oauth_sources_canonical_url_idx ON private.oauth_guide_sources(canonical_url);

-- 7. Evidence claims
CREATE TABLE private.oauth_evidence_claims (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  investigation_id uuid NOT NULL REFERENCES private.oauth_investigations(id) ON DELETE RESTRICT,
  run_id uuid NOT NULL REFERENCES private.oauth_investigation_runs(id) ON DELETE RESTRICT,
  stage_run_id uuid,
  test_run_id uuid,
  claim_key text,
  claim_text text NOT NULL,
  contradiction_group text,
  evidence_level text NOT NULL CHECK (evidence_level IN ('confirmed_through_testing','official_documentation','inferred','unknown')),
  confidence text NOT NULL CHECK (confidence IN ('high','medium','low')),
  verification text NOT NULL CHECK (verification IN ('verified','not_verified','partially_verified','conflicting','not_applicable')),
  source_refs jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(source_refs)='array'),
  observed_at timestamptz,
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metadata)='object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (run_id,stage_run_id) REFERENCES private.oauth_investigation_stage_runs(run_id,id) ON DELETE RESTRICT
);
CREATE INDEX oauth_evidence_investigation_run_idx ON private.oauth_evidence_claims(investigation_id,run_id);
CREATE INDEX oauth_evidence_contradiction_idx ON private.oauth_evidence_claims(contradiction_group)
  WHERE contradiction_group IS NOT NULL;
CREATE INDEX oauth_evidence_test_run_idx ON private.oauth_evidence_claims(test_run_id)
  WHERE test_run_id IS NOT NULL;

-- 8. Browser test runs
CREATE TABLE private.oauth_test_runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  investigation_id uuid NOT NULL REFERENCES private.oauth_investigations(id) ON DELETE RESTRICT,
  run_id uuid NOT NULL REFERENCES private.oauth_investigation_runs(id) ON DELETE RESTRICT,
  stage_run_id uuid,
  test_name text NOT NULL,
  test_type text NOT NULL,
  status text NOT NULL CHECK (status IN ('planned','running','completed','failed','skipped')),
  test_plan jsonb NOT NULL CHECK (jsonb_typeof(test_plan)='object'),
  execution_result jsonb NOT NULL CHECK (jsonb_typeof(execution_result)='object'),
  assertions jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(assertions)='array'),
  artifacts jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(artifacts)='array'),
  browser_metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(browser_metadata)='object'),
  error jsonb,
  started_at timestamptz,
  completed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (run_id,stage_run_id) REFERENCES private.oauth_investigation_stage_runs(run_id,id) ON DELETE RESTRICT
);
CREATE INDEX oauth_tests_investigation_run_idx ON private.oauth_test_runs(investigation_id,run_id,created_at);
CREATE INDEX oauth_tests_stage_created_idx ON private.oauth_test_runs(stage_run_id,created_at)
  WHERE stage_run_id IS NOT NULL;
ALTER TABLE private.oauth_test_runs ADD CONSTRAINT oauth_tests_run_id_uq UNIQUE (run_id,id);
ALTER TABLE private.oauth_evidence_claims
  ADD CONSTRAINT oauth_evidence_test_run_fk
  FOREIGN KEY (run_id,test_run_id) REFERENCES private.oauth_test_runs(run_id,id) ON DELETE RESTRICT;
ALTER TABLE private.oauth_guide_sources
  ADD CONSTRAINT oauth_sources_investigation_run_fk
  FOREIGN KEY (investigation_id,run_id) REFERENCES private.oauth_investigation_runs(investigation_id,id) ON DELETE RESTRICT;
ALTER TABLE private.oauth_evidence_claims
  ADD CONSTRAINT oauth_evidence_investigation_run_fk
  FOREIGN KEY (investigation_id,run_id) REFERENCES private.oauth_investigation_runs(investigation_id,id) ON DELETE RESTRICT;
ALTER TABLE private.oauth_test_runs
  ADD CONSTRAINT oauth_tests_investigation_run_fk
  FOREIGN KEY (investigation_id,run_id) REFERENCES private.oauth_investigation_runs(investigation_id,id) ON DELETE RESTRICT;
-- 9. Immutable published guide versions. Complete 18-section guide is JSONB.
CREATE TABLE private.oauth_guide_versions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  investigation_id uuid NOT NULL REFERENCES private.oauth_investigations(id) ON DELETE RESTRICT,
  source_run_id uuid NOT NULL REFERENCES private.oauth_investigation_runs(id) ON DELETE RESTRICT,
  version_number integer NOT NULL CHECK (version_number > 0),
  schema_version text NOT NULL,
  guide_json jsonb NOT NULL CHECK (jsonb_typeof(guide_json)='object'),
  readiness_score smallint CHECK (readiness_score BETWEEN 0 AND 100),
  readiness_breakdown jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(readiness_breakdown)='object'),
  content_hash text NOT NULL,
  published_at timestamptz NOT NULL DEFAULT now(),
  created_at timestamptz NOT NULL DEFAULT now(),
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metadata)='object'),
  UNIQUE (investigation_id,version_number)
);
CREATE INDEX oauth_guides_investigation_published_idx
  ON private.oauth_guide_versions(investigation_id,published_at DESC);
ALTER TABLE private.oauth_guide_versions
  ADD CONSTRAINT oauth_guides_investigation_run_fk
  FOREIGN KEY (investigation_id,source_run_id) REFERENCES private.oauth_investigation_runs(investigation_id,id) ON DELETE RESTRICT;

-- Cross-table ownership consistency for sources/evidence/tests/guides is enforced
-- in repository transactions and function checks; same-run stage links use composite FKs.

-- RLS: enable on all nine tables.
ALTER TABLE private.oauth_applications ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.oauth_investigations ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.oauth_investigation_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.oauth_investigation_stage_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.oauth_investigation_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.oauth_guide_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.oauth_evidence_claims ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.oauth_test_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.oauth_guide_versions ENABLE ROW LEVEL SECURITY;

-- Public prototype: API reads are public. API direct writes are restricted to
-- submission creation; review and guide/event writes use controlled functions.
DO $policies$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY[
    'oauth_applications','oauth_investigations','oauth_investigation_runs',
    'oauth_investigation_stage_runs','oauth_investigation_events',
    'oauth_guide_sources','oauth_evidence_claims','oauth_test_runs','oauth_guide_versions'
  ] LOOP
    EXECUTE format('CREATE POLICY %I ON private.%I FOR SELECT TO oauth_api USING (true)', t||'_api_read', t);
    EXECUTE format('CREATE POLICY %I ON private.%I FOR ALL TO oauth_function_owner USING (true) WITH CHECK (true)', t||'_function_owner_all', t);
  END LOOP;
END
$policies$;

CREATE POLICY oauth_investigations_api_insert ON private.oauth_investigations
  FOR INSERT TO oauth_api WITH CHECK (true);
CREATE POLICY oauth_investigations_worker_fenced ON private.oauth_investigations
  FOR ALL TO oauth_worker
  USING (EXISTS (SELECT 1 FROM private.oauth_investigation_runs r WHERE r.investigation_id=oauth_investigations.id))
  WITH CHECK (EXISTS (SELECT 1 FROM private.oauth_investigation_runs r WHERE r.investigation_id=oauth_investigations.id));
CREATE POLICY oauth_runs_api_insert ON private.oauth_investigation_runs
  FOR INSERT TO oauth_api WITH CHECK (status='queued' AND worker_id IS NULL AND lease_generation=0);

-- Worker capability fencing. The secret capability is supplied only as a transaction-local
-- setting; its digest must match the protected current run row. GUCs are not authority alone.
CREATE POLICY oauth_apps_worker_fenced ON private.oauth_applications
  FOR ALL TO oauth_worker
  USING (EXISTS (
    SELECT 1 FROM private.oauth_investigation_runs r
    WHERE r.id = nullif(current_setting('oauth.run_id',true),'')::uuid
      AND r.status='running' AND r.worker_id=current_setting('oauth.worker_id',true)
      AND r.lease_generation=nullif(current_setting('oauth.lease_generation',true),'')::bigint
      AND r.lease_expires_at > now()
      AND r.metadata->>'lease_capability_sha256' =
        encode(extensions.digest(convert_to(current_setting('oauth.lease_capability',true),'UTF8'),'sha256'),'hex')
  ))
  WITH CHECK (EXISTS (
    SELECT 1 FROM private.oauth_investigation_runs r
    WHERE r.id = nullif(current_setting('oauth.run_id',true),'')::uuid
      AND r.status='running' AND r.worker_id=current_setting('oauth.worker_id',true)
      AND r.lease_generation=nullif(current_setting('oauth.lease_generation',true),'')::bigint
      AND r.lease_expires_at > now()
      AND r.metadata->>'lease_capability_sha256' =
        encode(extensions.digest(convert_to(current_setting('oauth.lease_capability',true),'UTF8'),'sha256'),'hex')
  ));

-- The run policy validates the capability against the row itself. This avoids
-- recursive RLS when child-table policies look up the current run.
CREATE POLICY oauth_runs_worker_fenced ON private.oauth_investigation_runs
  FOR ALL TO oauth_worker
  USING (
    id = nullif(current_setting('oauth.run_id',true),'')::uuid
    AND status='running'
    AND worker_id=current_setting('oauth.worker_id',true)
    AND lease_generation=nullif(current_setting('oauth.lease_generation',true),'')::bigint
    AND lease_expires_at > now()
    AND metadata->>'lease_capability_sha256' =
      encode(extensions.digest(convert_to(current_setting('oauth.lease_capability',true),'UTF8'),'sha256'),'hex')
  )
  WITH CHECK (
    id = nullif(current_setting('oauth.run_id',true),'')::uuid
    AND status='running'
    AND worker_id=current_setting('oauth.worker_id',true)
    AND lease_generation=nullif(current_setting('oauth.lease_generation',true),'')::bigint
    AND lease_expires_at > now()
    AND metadata->>'lease_capability_sha256' =
      encode(extensions.digest(convert_to(current_setting('oauth.lease_capability',true),'UTF8'),'sha256'),'hex')
  );

-- Child tables validate their run_id against the single visible fenced run row.
DO $worker_policies$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY[
    'oauth_investigation_stage_runs','oauth_guide_sources','oauth_evidence_claims','oauth_test_runs'
  ] LOOP
    EXECUTE format($p$
      CREATE POLICY %I ON private.%I FOR ALL TO oauth_worker
      USING (EXISTS (SELECT 1 FROM private.oauth_investigation_runs r WHERE r.id=run_id))
      WITH CHECK (EXISTS (SELECT 1 FROM private.oauth_investigation_runs r WHERE r.id=run_id))
    $p$, t||'_worker_fenced', t);
  END LOOP;
END
$worker_policies$;

-- Worker can read events/guides but cannot insert/update/delete them directly.
CREATE POLICY oauth_events_worker_read ON private.oauth_investigation_events
  FOR SELECT TO oauth_worker USING (run_id=nullif(current_setting('oauth.run_id',true),'')::uuid);
CREATE POLICY oauth_guides_worker_read ON private.oauth_guide_versions
  FOR SELECT TO oauth_worker USING (source_run_id=nullif(current_setting('oauth.run_id',true),'')::uuid);

-- Grants. No DELETE to application roles. Event and guide writes only through functions.
GRANT SELECT ON
  private.oauth_applications, private.oauth_investigations,
  private.oauth_investigation_stage_runs, private.oauth_investigation_events,
  private.oauth_guide_sources, private.oauth_evidence_claims, private.oauth_test_runs,
  private.oauth_guide_versions TO oauth_api;
-- API must not read worker identity, lease data, lease generation, or the capability digest.
GRANT SELECT (id,investigation_id,run_number,execution_mode,status,available_at,attempt_count,
  claim_count,last_event_sequence,idempotency_key,request_hash,response_json,started_at,
  completed_at,last_error,created_at,updated_at)
  ON private.oauth_investigation_runs TO oauth_api;
GRANT INSERT (submitted_input,submitted_url,scenario_input,create_idempotency_key,create_request_hash,create_response_json)
  ON private.oauth_investigations TO oauth_api;
GRANT INSERT (investigation_id,run_number,execution_mode,status,available_at,idempotency_key,request_hash,response_json)
  ON private.oauth_investigation_runs TO oauth_api;

GRANT SELECT ON
  private.oauth_applications, private.oauth_investigations, private.oauth_investigation_runs,
  private.oauth_investigation_stage_runs, private.oauth_investigation_events,
  private.oauth_guide_sources, private.oauth_evidence_claims, private.oauth_test_runs,
  private.oauth_guide_versions TO oauth_worker;
GRANT INSERT (canonical_name,normalized_name,identity_key,canonical_domain,website_url,developer_url,composio_toolkit_slug,aliases,metadata)
  ON private.oauth_applications TO oauth_worker;
GRANT UPDATE (canonical_name,normalized_name,canonical_domain,website_url,developer_url,composio_toolkit_slug,aliases,metadata,updated_at)
  ON private.oauth_applications TO oauth_worker;
GRANT UPDATE (application_id,updated_at) ON private.oauth_investigations TO oauth_worker;
GRANT UPDATE (attempt_count,updated_at) ON private.oauth_investigation_runs TO oauth_worker;
GRANT INSERT (run_id,stage_name,attempt_number,input_json,output_json,updated_at)
  ON private.oauth_investigation_stage_runs TO oauth_worker;
GRANT UPDATE (output_json,updated_at)
  ON private.oauth_investigation_stage_runs TO oauth_worker;
GRANT INSERT (investigation_id,run_id,stage_run_id,source_url,canonical_url,title,source_authority,retrieval_status,http_status,retrieved_at,content_hash,content_excerpt,metadata)
  ON private.oauth_guide_sources TO oauth_worker;
GRANT UPDATE (stage_run_id,source_url,canonical_url,title,source_authority,retrieval_status,http_status,retrieved_at,content_hash,content_excerpt,metadata)
  ON private.oauth_guide_sources TO oauth_worker;
GRANT INSERT (investigation_id,run_id,stage_run_id,test_run_id,claim_key,claim_text,contradiction_group,evidence_level,confidence,verification,source_refs,observed_at,metadata)
  ON private.oauth_evidence_claims TO oauth_worker;
GRANT UPDATE (stage_run_id,test_run_id,claim_key,claim_text,contradiction_group,evidence_level,confidence,verification,source_refs,observed_at,metadata)
  ON private.oauth_evidence_claims TO oauth_worker;
GRANT INSERT (id,investigation_id,run_id,stage_run_id,test_name,test_type,status,test_plan,execution_result,assertions,artifacts,browser_metadata,error,started_at,completed_at)
  ON private.oauth_test_runs TO oauth_worker;
GRANT UPDATE (stage_run_id,test_name,test_type,status,test_plan,execution_result,assertions,artifacts,browser_metadata,error,started_at,completed_at)
  ON private.oauth_test_runs TO oauth_worker;

-- Function owner needs controlled access for SECURITY DEFINER bodies.
GRANT SELECT,INSERT,UPDATE ON
  private.oauth_applications, private.oauth_investigations, private.oauth_investigation_runs,
  private.oauth_investigation_stage_runs, private.oauth_investigation_events,
  private.oauth_guide_sources, private.oauth_evidence_claims, private.oauth_test_runs,
  private.oauth_guide_versions TO oauth_function_owner;
GRANT USAGE ON SCHEMA private TO oauth_function_owner;


-- Narrow read projection for investigation-level reviews. The API must not receive
-- oauth_investigation_runs.metadata because it also contains the worker lease digest.
CREATE VIEW private.oauth_investigation_run_review_state AS
SELECT id AS run_id, investigation_id, metadata->'review_state' AS review_state
FROM private.oauth_investigation_runs
WHERE metadata ? 'review_state';
GRANT SELECT ON private.oauth_investigation_run_review_state TO oauth_api;

-- Lock down default function execution and define exact signatures below.
REVOKE ALL ON
  private.oauth_applications, private.oauth_investigations, private.oauth_investigation_runs,
  private.oauth_investigation_stage_runs, private.oauth_investigation_events,
  private.oauth_guide_sources, private.oauth_evidence_claims, private.oauth_test_runs,
  private.oauth_guide_versions FROM PUBLIC, anon, authenticated, service_role;

-- ---------------------------------------------------------------------------
-- Function 1: claim next queued or expired-running run.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION private.oauth_claim_next_run(
  p_worker_id text,
  p_lease_duration_seconds integer
)
RETURNS TABLE(
  run_id uuid, investigation_id uuid, run_number integer, execution_mode text,
  lease_generation bigint, lease_expires_at timestamptz, lease_capability text
)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, private, extensions
AS $fn$
DECLARE        v_run private.oauth_investigation_runs%ROWTYPE;
       v_cap text;
BEGIN
  IF session_user <> 'oauth_worker' THEN RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='worker role required'; END IF;
  IF p_worker_id IS NULL OR length(btrim(p_worker_id))=0 OR p_lease_duration_seconds IS NULL OR p_lease_duration_seconds NOT BETWEEN 30 AND 3600 THEN
    RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='invalid claim arguments';
  END IF;

  SELECT r.* INTO v_run
  FROM private.oauth_investigation_runs r
  WHERE (r.status='queued' AND r.available_at<=clock_timestamp())
     OR (r.status='running' AND r.lease_expires_at<=clock_timestamp())
     OR (r.status='needs_review' AND r.available_at<=clock_timestamp()
         AND r.metadata->>'review_resume_mode' IN
           ('evaluate_response','continue_with_limitation','await_new_review'))
  ORDER BY r.available_at,r.created_at
  FOR UPDATE SKIP LOCKED LIMIT 1;

  IF NOT FOUND THEN RETURN; END IF;

  -- Do not claim if another active run exists for this investigation.
  IF EXISTS (
    SELECT 1 FROM private.oauth_investigation_runs x
    WHERE x.investigation_id=v_run.investigation_id AND x.id<>v_run.id
      AND x.status IN ('queued','running','needs_review')
  ) THEN RETURN; END IF;

  v_cap := encode(extensions.gen_random_bytes(32),'hex');
  UPDATE private.oauth_investigation_runs r SET
    status='running', worker_id=p_worker_id,
    lease_expires_at=clock_timestamp()+make_interval(secs=>p_lease_duration_seconds),
    heartbeat_at=clock_timestamp(), lease_generation=r.lease_generation+1,
    claim_count=r.claim_count+1,
    started_at=coalesce(r.started_at,clock_timestamp()),
    metadata=(r.metadata - 'lease_capability_sha256') ||
      jsonb_build_object('lease_capability_sha256',
        encode(extensions.digest(convert_to(v_cap,'UTF8'),'sha256'),'hex')),
    updated_at=clock_timestamp()
  WHERE r.id=v_run.id
  RETURNING r.* INTO v_run;

  run_id:=v_run.id; investigation_id:=v_run.investigation_id; run_number:=v_run.run_number;
  execution_mode:=v_run.execution_mode; lease_generation:=v_run.lease_generation;
  lease_expires_at:=v_run.lease_expires_at; lease_capability:=v_cap;
  RETURN NEXT;
END
$fn$;

-- ---------------------------------------------------------------------------
-- Function 2: lease renewal. Expired leases cannot be revived.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION private.oauth_renew_run_lease(
  p_run_id uuid,p_worker_id text,p_lease_generation bigint,p_lease_capability text,
  p_lease_duration_seconds integer
)
RETURNS TABLE(heartbeat_at timestamptz,lease_expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, private, extensions
AS $fn$
DECLARE v_row private.oauth_investigation_runs%ROWTYPE;
BEGIN
  IF session_user <> 'oauth_worker' THEN RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='worker role required'; END IF;
  IF p_lease_duration_seconds IS NULL OR p_lease_duration_seconds NOT BETWEEN 30 AND 3600 OR p_lease_capability IS NULL OR p_lease_capability !~ '^[0-9a-f]{64}$' OR p_worker_id IS NULL OR p_lease_generation IS NULL THEN
    RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='invalid renewal arguments';
  END IF;
  SELECT * INTO v_row FROM private.oauth_investigation_runs WHERE id=p_run_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='P0002', MESSAGE='run not found'; END IF;
  IF v_row.status<>'running' OR v_row.worker_id<>p_worker_id
     OR v_row.lease_generation<>p_lease_generation
     OR v_row.lease_expires_at IS NULL OR v_row.lease_expires_at<=clock_timestamp()
     OR v_row.metadata->>'lease_capability_sha256' IS NULL OR v_row.metadata->>'lease_capability_sha256' <>
       encode(extensions.digest(convert_to(p_lease_capability,'UTF8'),'sha256'),'hex') THEN    RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='lease is stale or invalid';
  END IF;
  UPDATE private.oauth_investigation_runs SET
    heartbeat_at=clock_timestamp(),
    lease_expires_at=clock_timestamp()+make_interval(secs=>p_lease_duration_seconds),
    updated_at=clock_timestamp()
  WHERE id=p_run_id
  RETURNING oauth_investigation_runs.heartbeat_at,oauth_investigation_runs.lease_expires_at
  INTO heartbeat_at,lease_expires_at;
  RETURN NEXT;
END
$fn$;

-- ---------------------------------------------------------------------------
-- Function 3: append event, allocate sequence, idempotency, lifecycle projection.
-- Domain row writes remain repository operations in the same transaction.
-- ---------------------------------------------------------------------------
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

-- ---------------------------------------------------------------------------
-- Function 4: immutable guide publication. p_content_hash is the SHA-256 of the
-- draft guide's PostgreSQL JSONB text. The function injects canonical application/run/version
-- metadata, then stores the hash of the final published JSONB document. Full nested validation
-- is performed by FastAPI/Pydantic; SQL enforces critical structural invariants.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION private.oauth_publish_guide(
  p_investigation_id uuid,p_source_run_id uuid,p_guide_json jsonb,p_content_hash text,
  p_worker_id text,p_lease_generation bigint,p_lease_capability text
)
RETURNS TABLE(guide_version_id uuid,version_number integer,schema_version text,
  readiness_score smallint,published_at timestamptz,content_hash text)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, private, extensions
AS $fn$
DECLARE        v_run private.oauth_investigation_runs%ROWTYPE; v_version integer; v_id uuid;
       v_schema text; v_score smallint; v_hash text; v_draft_hash text; v_final_guide jsonb;
       v_application_id uuid; v_published_at timestamptz;
       v_keys text[] := ARRAY['schema_version','application','scenario','managed_auth','overview','readiness',
  'estimates','prerequisites','oauth_configuration','setup_steps','approval','blockers','agent_vs_human',
  'testing','sources','evidence_summary','limitations','metadata'];
BEGIN
  IF session_user<>'oauth_worker' THEN RAISE EXCEPTION USING ERRCODE='42501',MESSAGE='worker role required'; END IF;
  SELECT * INTO v_run FROM private.oauth_investigation_runs
    WHERE id=p_source_run_id AND investigation_id=p_investigation_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='P0002',MESSAGE='source run not found'; END IF;
  IF p_worker_id IS NULL OR p_lease_generation IS NULL OR p_lease_capability IS NULL
     OR p_lease_capability !~ '^[0-9a-f]{64}$' OR v_run.status<>'running' OR v_run.worker_id IS DISTINCT FROM p_worker_id
     OR v_run.lease_generation<>p_lease_generation OR v_run.lease_expires_at IS NULL OR v_run.lease_expires_at<=clock_timestamp()
     OR v_run.metadata->>'lease_capability_sha256' IS NULL OR v_run.metadata->>'lease_capability_sha256' <>
       encode(extensions.digest(convert_to(p_lease_capability,'UTF8'),'sha256'),'hex') THEN
    RAISE EXCEPTION USING ERRCODE='42501',MESSAGE='lease invalid for guide publication';
  END IF;
  IF p_guide_json IS NULL OR jsonb_typeof(p_guide_json)<>'object' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='guide must be a JSON object';
  END IF;
  IF (SELECT count(*) FROM jsonb_object_keys(p_guide_json))<>18 OR NOT (p_guide_json ?& v_keys) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='guide must contain exactly the 18 required top-level sections';
  END IF;
  v_schema:=p_guide_json->>'schema_version';
  IF v_schema IS DISTINCT FROM '1.0' THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='unsupported guide schema_version'; END IF;
  v_score:=nullif(p_guide_json#>>'{readiness,score}','')::smallint;
  IF v_score IS NOT NULL AND v_score NOT BETWEEN 0 AND 100 THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='readiness score outside 0..100';
  END IF;
  v_draft_hash:=encode(extensions.digest(convert_to(p_guide_json::text,'UTF8'),'sha256'),'hex');
  IF p_content_hash IS DISTINCT FROM v_draft_hash THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='draft content_hash mismatch; hash PostgreSQL JSONB text';
  END IF;

  SELECT application_id INTO v_application_id
    FROM private.oauth_investigations WHERE id=p_investigation_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='P0002',MESSAGE='investigation not found'; END IF;
  IF v_application_id IS NULL THEN RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='application identity must be resolved before publication'; END IF;
  IF nullif(p_guide_json#>>'{application,id}','') IS NOT NULL
     AND (p_guide_json#>>'{application,id}')::uuid IS DISTINCT FROM v_application_id THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='guide application.id does not match investigation application';
  END IF;
  IF nullif(p_guide_json#>>'{metadata,investigation_run_id}','') IS NOT NULL
     AND (p_guide_json#>>'{metadata,investigation_run_id}')::uuid IS DISTINCT FROM p_source_run_id THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='guide metadata investigation_run_id does not match source run';
  END IF;

  SELECT coalesce(max(g.version_number),0)+1 INTO v_version
    FROM private.oauth_guide_versions g WHERE g.investigation_id=p_investigation_id;
  v_final_guide:=jsonb_set(p_guide_json,'{application,id}',to_jsonb(v_application_id::text),true);
  v_final_guide:=jsonb_set(v_final_guide,'{metadata,investigation_run_id}',to_jsonb(p_source_run_id::text),true);
  v_final_guide:=jsonb_set(v_final_guide,'{metadata,guide_version}',to_jsonb(v_version),true);
  v_hash:=encode(extensions.digest(convert_to(v_final_guide::text,'UTF8'),'sha256'),'hex');
  v_published_at:=clock_timestamp();
  v_id:=gen_random_uuid();
  INSERT INTO private.oauth_guide_versions(
    id,investigation_id,source_run_id,version_number,schema_version,guide_json,
    readiness_score,readiness_breakdown,content_hash,published_at,created_at,metadata
  ) VALUES (
    v_id,p_investigation_id,p_source_run_id,v_version,v_schema,v_final_guide,v_score,
    coalesce(v_final_guide->'readiness','{}'::jsonb),v_hash,v_published_at,v_published_at,'{}'::jsonb
  );
  guide_version_id:=v_id; version_number:=v_version; schema_version:=v_schema;
  readiness_score:=v_score; published_at:=v_published_at; content_hash:=v_hash;
  RETURN NEXT;
END
$fn$;

-- ---------------------------------------------------------------------------
-- Function 5: first-valid-response-wins review response with JSONB idempotency.
-- Canonical request hash is SHA-256 over the normalized request object:
-- {investigation_id, review_id, action, response}. FastAPI uses the shared Python serializer
-- json.dumps(sort_keys=True,separators=(',', ':'),ensure_ascii=False,allow_nan=False), UTF-8,
-- SHA-256; see oauth_review_idempotency_reference.py and shared test vectors. PostgreSQL
-- validates hash shape and replay equality; it does not recompute the request hash.
-- Exact replays return the saved API response. Once all pending reviews are resolved,
-- the function writes a review_resume_mode marker. The orchestrator decides what to do next;
-- oauth_claim_next_run may claim a needs_review run only when that explicit marker exists.
-- Investigation-level reviews use run metadata.review_state.
-- ---------------------------------------------------------------------------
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
BEGIN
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
       p_response->>'resolution' NOT IN ('approved','rejected','provided_information','selected_option','confirmed','other')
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
  IF v_run.status NOT IN ('running','needs_review') THEN
    RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='review cannot be resolved outside a running or needs_review run';
  END IF;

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
      IF p_response->>'resolution'<>'selected_option'
         OR p_response->'decision' IS DISTINCT FROM (p_response->'submitted_inputs')->(v_review#>>'{required_input,inputs,0,input_key}') THEN
        RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='single_select decision must equal selected input value';
      END IF;
    ELSIF p_response->>'resolution'<>'selected_option' OR p_response->'decision' IS DISTINCT FROM p_response->'submitted_inputs' THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='multi-input decision must equal submitted_inputs';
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
  v_type:=CASE p_action WHEN 'complete' THEN 'review.completed' ELSE 'review.dismissed' END;
  v_disposition:=CASE WHEN coalesce((v_review#>>'{context,can_continue_without_resolution}')::boolean,false)
    THEN 'continue_with_limitation' ELSE 'await_new_review' END;
  v_api:=jsonb_build_object(
    'investigation_id',p_investigation_id,'review_id',p_review_id,
    'review_state',CASE p_action WHEN 'complete' THEN 'completed' ELSE 'dismissed' END,
    'recorded_at',v_event_timestamp,'event_id',v_event_id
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

  v_seq:=v_run.last_event_sequence+1;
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

-- Ownership and execute grants.
ALTER FUNCTION private.oauth_claim_next_run(text,integer) OWNER TO oauth_function_owner;
ALTER FUNCTION private.oauth_renew_run_lease(uuid,text,bigint,text,integer) OWNER TO oauth_function_owner;
ALTER FUNCTION private.oauth_append_event(jsonb,text,bigint,text) OWNER TO oauth_function_owner;
ALTER FUNCTION private.oauth_publish_guide(uuid,uuid,jsonb,text,text,bigint,text) OWNER TO oauth_function_owner;
ALTER FUNCTION private.oauth_respond_to_review(uuid,uuid,text,jsonb,text,text) OWNER TO oauth_function_owner;
ALTER VIEW private.oauth_investigation_run_review_state OWNER TO oauth_function_owner;
REVOKE CREATE ON SCHEMA private FROM oauth_function_owner;

REVOKE ALL ON FUNCTION private.oauth_claim_next_run(text,integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION private.oauth_renew_run_lease(uuid,text,bigint,text,integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION private.oauth_append_event(jsonb,text,bigint,text) FROM PUBLIC;
REVOKE ALL ON FUNCTION private.oauth_publish_guide(uuid,uuid,jsonb,text,text,bigint,text) FROM PUBLIC;
REVOKE ALL ON FUNCTION private.oauth_respond_to_review(uuid,uuid,text,jsonb,text,text) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION private.oauth_claim_next_run(text,integer) TO oauth_worker;
GRANT EXECUTE ON FUNCTION private.oauth_renew_run_lease(uuid,text,bigint,text,integer) TO oauth_worker;
GRANT EXECUTE ON FUNCTION private.oauth_append_event(jsonb,text,bigint,text) TO oauth_api,oauth_worker;
GRANT EXECUTE ON FUNCTION private.oauth_publish_guide(uuid,uuid,jsonb,text,text,bigint,text) TO oauth_worker;
GRANT EXECUTE ON FUNCTION private.oauth_respond_to_review(uuid,uuid,text,jsonb,text,text) TO oauth_api;

-- Function owner requires the referenced extension functions.
GRANT EXECUTE ON FUNCTION extensions.digest(bytea,text) TO oauth_function_owner;
GRANT EXECUTE ON FUNCTION extensions.gen_random_bytes(integer) TO oauth_function_owner;
REVOKE oauth_function_owner FROM CURRENT_USER;

-- Revoke any accidental direct mutation rights on append-only/immutable tables.
REVOKE INSERT,UPDATE,DELETE ON private.oauth_investigation_events FROM oauth_api,oauth_worker;
REVOKE INSERT,UPDATE,DELETE ON private.oauth_guide_versions FROM oauth_api,oauth_worker;
REVOKE UPDATE,DELETE ON private.oauth_investigation_events,private.oauth_guide_versions FROM oauth_function_owner;

-- Function owner policies allow SECURITY DEFINER functions to operate while the owner
-- remains NOBYPASSRLS and does not own the tables.
-- Ensure all tables are owned by the migration owner (not the function owner).
DO $ownership_check$
BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    JOIN pg_roles r ON r.oid=c.relowner
    WHERE n.nspname='private' AND c.relkind='r' AND c.relname LIKE 'oauth_%'
      AND r.rolname='oauth_function_owner'
  ) THEN RAISE EXCEPTION 'oauth_function_owner must not own OAuth tables'; END IF;
END
$ownership_check$;

-- SQLSTATE to HTTP mapping for FastAPI (sanitize DB detail before returning):
-- 22023 -> 422 validation; P0002 -> 404; P0001 -> 409 domain/idempotency conflict;
-- 42501 -> 403 authorization or 409 stale lease; 23505 -> 409 known uniqueness conflict;
-- 23514 -> 409 lifecycle/constraint conflict or 422 invalid input;
-- 40001 -> retry transaction safely; 57014 -> 503/504 according to timeout source.
-- Functions do not COMMIT. Caller transaction is the atomic boundary. Realtime
-- notifications are emitted by the application only after successful COMMIT.

COMMIT;

-- Post-migration manual verification (run separately; not part of migration):
-- SELECT schemaname,tablename,rowsecurity FROM pg_tables
-- WHERE schemaname='private' AND tablename LIKE 'oauth_%';
-- SELECT proname,pg_get_function_identity_arguments(oid) FROM pg_proc
-- JOIN pg_namespace n ON n.oid=pronamespace WHERE n.nspname='private' AND proname LIKE 'oauth_%';