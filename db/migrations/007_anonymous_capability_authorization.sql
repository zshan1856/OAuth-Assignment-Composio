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

COMMIT;
