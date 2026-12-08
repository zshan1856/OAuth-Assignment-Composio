-- Rollback candidate for Migration 007. Execute only in disposable validation
-- or as part of an explicitly approved rollback plan.
BEGIN;

DROP POLICY IF EXISTS oauth_investigations_api_capability_read ON private.oauth_investigations;
DROP POLICY IF EXISTS oauth_investigations_api_capability_insert ON private.oauth_investigations;
DROP POLICY IF EXISTS oauth_runs_api_capability_read ON private.oauth_investigation_runs;
DROP POLICY IF EXISTS oauth_runs_api_capability_insert ON private.oauth_investigation_runs;
DROP POLICY IF EXISTS oauth_stage_runs_api_capability_read ON private.oauth_investigation_stage_runs;
DROP POLICY IF EXISTS oauth_events_api_capability_read ON private.oauth_investigation_events;
DROP POLICY IF EXISTS oauth_sources_api_capability_read ON private.oauth_guide_sources;
DROP POLICY IF EXISTS oauth_evidence_api_capability_read ON private.oauth_evidence_claims;
DROP POLICY IF EXISTS oauth_tests_api_capability_read ON private.oauth_test_runs;
DROP POLICY IF EXISTS oauth_guides_api_capability_read ON private.oauth_guide_versions;

CREATE POLICY oauth_investigations_api_read
  ON private.oauth_investigations FOR SELECT TO oauth_api USING (true);
CREATE POLICY oauth_investigation_runs_api_read
  ON private.oauth_investigation_runs FOR SELECT TO oauth_api USING (true);
CREATE POLICY oauth_investigation_stage_runs_api_read
  ON private.oauth_investigation_stage_runs FOR SELECT TO oauth_api USING (true);
CREATE POLICY oauth_investigation_events_api_read
  ON private.oauth_investigation_events FOR SELECT TO oauth_api USING (true);
CREATE POLICY oauth_guide_sources_api_read
  ON private.oauth_guide_sources FOR SELECT TO oauth_api USING (true);
CREATE POLICY oauth_evidence_claims_api_read
  ON private.oauth_evidence_claims FOR SELECT TO oauth_api USING (true);
CREATE POLICY oauth_test_runs_api_read
  ON private.oauth_test_runs FOR SELECT TO oauth_api USING (true);
CREATE POLICY oauth_guide_versions_api_read
  ON private.oauth_guide_versions FOR SELECT TO oauth_api USING (true);

CREATE POLICY oauth_investigations_api_insert
  ON private.oauth_investigations FOR INSERT TO oauth_api WITH CHECK (true);
CREATE POLICY oauth_runs_api_insert
  ON private.oauth_investigation_runs FOR INSERT TO oauth_api
  WITH CHECK (status='queued' AND worker_id IS NULL AND lease_generation=0);

CREATE OR REPLACE VIEW private.oauth_investigation_run_review_state AS
SELECT id AS run_id, investigation_id, metadata->'review_state' AS review_state
FROM private.oauth_investigation_runs
WHERE metadata ? 'review_state';

REVOKE SELECT ON private.oauth_api_guide_access FROM oauth_api;
DROP VIEW private.oauth_api_guide_access;

REVOKE INSERT (workspace_token_hash, guide_share_token_hash)
  ON private.oauth_investigations FROM oauth_api;

DROP INDEX IF EXISTS private.oauth_investigations_workspace_created_idx;
ALTER TABLE private.oauth_investigations
  DROP CONSTRAINT IF EXISTS oauth_investigations_capability_hashes_ck,
  DROP COLUMN IF EXISTS workspace_token_hash,
  DROP COLUMN IF EXISTS guide_share_token_hash;

COMMIT;
