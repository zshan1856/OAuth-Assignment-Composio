-- Migration 007: anonymous capability authorization.
-- Candidate only: validate in disposable PostgreSQL 17 CI before any shared deployment.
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

-- Existing prototype rows remain NULL and are intentionally invisible to browser API roles.
-- Never assign them to a shared/default anonymous workspace.
-- Narrow owner-executed projection for guide-share RLS. It exposes only the
-- investigation IDs matching the transaction-local read-only capability.
CREATE OR REPLACE VIEW private.oauth_api_guide_access
WITH (security_barrier=true) AS
SELECT id AS investigation_id
FROM private.oauth_investigations
WHERE current_setting('oauth.capability_scope', true)='guide'
  AND guide_share_token_hash =
    CASE WHEN current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
      THEN decode(current_setting('oauth.capability_hash', true),'hex') END;
ALTER VIEW private.oauth_api_guide_access OWNER TO oauth_function_owner;
GRANT SELECT ON private.oauth_api_guide_access TO oauth_api;

DROP POLICY IF EXISTS oauth_investigations_api_read ON private.oauth_investigations;
DROP POLICY IF EXISTS oauth_investigations_api_insert ON private.oauth_investigations;
DROP POLICY IF EXISTS oauth_investigations_api_read ON private.oauth_investigations;

-- Replace the original broad SELECT policies on all investigation-owned tables.
DROP POLICY IF EXISTS oauth_investigations_api_read ON private.oauth_investigations;
DROP POLICY IF EXISTS oauth_investigation_runs_api_read ON private.oauth_investigation_runs;
DROP POLICY IF EXISTS oauth_investigation_stage_runs_api_read ON private.oauth_investigation_stage_runs;
DROP POLICY IF EXISTS oauth_investigation_events_api_read ON private.oauth_investigation_events;
DROP POLICY IF EXISTS oauth_guide_sources_api_read ON private.oauth_guide_sources;
DROP POLICY IF EXISTS oauth_evidence_claims_api_read ON private.oauth_evidence_claims;
DROP POLICY IF EXISTS oauth_test_runs_api_read ON private.oauth_test_runs;
DROP POLICY IF EXISTS oauth_guide_versions_api_read ON private.oauth_guide_versions;

-- Migration 003 names policies as <table>_api_read.
DROP POLICY IF EXISTS oauth_investigations_api_read ON private.oauth_investigations;
DROP POLICY IF EXISTS oauth_investigation_runs_api_read ON private.oauth_investigation_runs;
DROP POLICY IF EXISTS oauth_investigation_stage_runs_api_read ON private.oauth_investigation_stage_runs;
DROP POLICY IF EXISTS oauth_investigation_events_api_read ON private.oauth_investigation_events;
DROP POLICY IF EXISTS oauth_guide_sources_api_read ON private.oauth_guide_sources;
DROP POLICY IF EXISTS oauth_evidence_claims_api_read ON private.oauth_evidence_claims;
DROP POLICY IF EXISTS oauth_test_runs_api_read ON private.oauth_test_runs;
DROP POLICY IF EXISTS oauth_guide_versions_api_read ON private.oauth_guide_versions;

-- Helper expression is repeated inline so policy evaluation does not depend on a
-- caller-executable SECURITY DEFINER function. Only the API server sets these
-- transaction-local values after validating the bearer capability.
CREATE POLICY oauth_investigations_api_capability_read
ON private.oauth_investigations FOR SELECT TO oauth_api
USING (
  current_setting('oauth.capability_scope', true)='workspace'
  AND workspace_token_hash =
    CASE WHEN current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
      THEN decode(current_setting('oauth.capability_hash', true),'hex') END
);

CREATE POLICY oauth_investigations_api_capability_insert
ON private.oauth_investigations FOR INSERT TO oauth_api
WITH CHECK (
  current_setting('oauth.capability_scope', true)='workspace'
  AND workspace_token_hash =
    CASE WHEN current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
      THEN decode(current_setting('oauth.capability_hash', true),'hex') END
  AND octet_length(guide_share_token_hash)=32
);

CREATE POLICY oauth_runs_api_capability_read
ON private.oauth_investigation_runs FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_investigation_runs.investigation_id
));

DROP POLICY IF EXISTS oauth_runs_api_insert ON private.oauth_investigation_runs;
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
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigation_runs r
  JOIN private.oauth_investigations i ON i.id=r.investigation_id
  WHERE r.id=oauth_investigation_events.run_id
));

CREATE POLICY oauth_sources_api_capability_read
ON private.oauth_guide_sources FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_guide_sources.investigation_id
));

CREATE POLICY oauth_evidence_api_capability_read
ON private.oauth_evidence_claims FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_evidence_claims.investigation_id
));

CREATE POLICY oauth_tests_api_capability_read
ON private.oauth_test_runs FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_test_runs.investigation_id
));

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

-- API 1 inserts the two server-computed hashes. No SELECT privilege is granted
-- for either hash, and no browser token is stored in JSON or event data.
GRANT INSERT (workspace_token_hash, guide_share_token_hash)
  ON private.oauth_investigations TO oauth_api;

-- This narrow review-state view intentionally retains owner execution because
-- oauth_api has no SELECT privilege on runs.metadata (it contains worker lease
-- capability digests). Scope the view itself to the validated workspace context.
CREATE OR REPLACE VIEW private.oauth_investigation_run_review_state AS
SELECT r.id AS run_id, r.investigation_id, r.metadata->'review_state' AS review_state
FROM private.oauth_investigation_runs r
JOIN private.oauth_investigations i ON i.id=r.investigation_id
WHERE i.workspace_token_hash =
  CASE WHEN current_setting('oauth.capability_scope', true)='workspace'
        AND current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'

COMMIT;

            THEN decode(current_setting('oauth.capability_hash', true),'hex') END
    )
  )
);

CREATE POLICY oauth_events_api_capability_read
ON private.oauth_investigation_events FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigation_runs r
  JOIN private.oauth_investigations i ON i.id=r.investigation_id
  WHERE r.id=oauth_investigation_events.run_id
));

CREATE POLICY oauth_sources_api_capability_read
ON private.oauth_guide_sources FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_guide_sources.investigation_id
));

CREATE POLICY oauth_evidence_api_capability_read
ON private.oauth_evidence_claims FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_evidence_claims.investigation_id
));

CREATE POLICY oauth_tests_api_capability_read
ON private.oauth_test_runs FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_test_runs.investigation_id
));

CREATE POLICY oauth_guides_api_capability_read
ON private.oauth_guide_versions FOR SELECT TO oauth_api
USING (
  EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_versions.investigation_id
  )
  OR EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_versions.investigation_id
      AND current_setting('oauth.capability_scope', true)='guide'
      AND i.guide_share_token_hash =
        CASE WHEN current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
          THEN decode(current_setting('oauth.capability_hash', true),'hex') END
  )
);

-- API 1 inserts the two server-computed hashes. No SELECT privilege is granted
-- for either hash, and no browser token is stored in JSON or event data.
GRANT INSERT (workspace_token_hash, guide_share_token_hash)
  ON private.oauth_investigations TO oauth_api;

-- The review-state view previously ran with owner privileges and could bypass
-- the base-table RLS policy. Force invoker semantics for the API caller.
ALTER VIEW private.oauth_investigation_run_review_state
  SET (security_invoker = true);

COMMIT;

    THEN decode(current_setting('oauth.capability_hash', true),'hex') END;

COMMIT;

            THEN decode(current_setting('oauth.capability_hash', true),'hex') END
    )
  )
);

CREATE POLICY oauth_events_api_capability_read
ON private.oauth_investigation_events FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigation_runs r
  JOIN private.oauth_investigations i ON i.id=r.investigation_id
  WHERE r.id=oauth_investigation_events.run_id
));

CREATE POLICY oauth_sources_api_capability_read
ON private.oauth_guide_sources FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_guide_sources.investigation_id
));

CREATE POLICY oauth_evidence_api_capability_read
ON private.oauth_evidence_claims FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_evidence_claims.investigation_id
));

CREATE POLICY oauth_tests_api_capability_read
ON private.oauth_test_runs FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_test_runs.investigation_id
));

CREATE POLICY oauth_guides_api_capability_read
ON private.oauth_guide_versions FOR SELECT TO oauth_api
USING (
  EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_versions.investigation_id
  )
  OR EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_versions.investigation_id
      AND current_setting('oauth.capability_scope', true)='guide'
      AND i.guide_share_token_hash =
        CASE WHEN current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
          THEN decode(current_setting('oauth.capability_hash', true),'hex') END
  )
);

-- API 1 inserts the two server-computed hashes. No SELECT privilege is granted
-- for either hash, and no browser token is stored in JSON or event data.
GRANT INSERT (workspace_token_hash, guide_share_token_hash)
  ON private.oauth_investigations TO oauth_api;

-- The review-state view previously ran with owner privileges and could bypass
-- the base-table RLS policy. Force invoker semantics for the API caller.
ALTER VIEW private.oauth_investigation_run_review_state
  SET (security_invoker = true);

COMMIT;

  )
);

CREATE POLICY oauth_events_api_capability_read
ON private.oauth_investigation_events FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigation_runs r
  JOIN private.oauth_investigations i ON i.id=r.investigation_id
  WHERE r.id=oauth_investigation_events.run_id
));

CREATE POLICY oauth_sources_api_capability_read
ON private.oauth_guide_sources FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_guide_sources.investigation_id
));

CREATE POLICY oauth_evidence_api_capability_read
ON private.oauth_evidence_claims FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_evidence_claims.investigation_id
));

CREATE POLICY oauth_tests_api_capability_read
ON private.oauth_test_runs FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_test_runs.investigation_id
));

CREATE POLICY oauth_guides_api_capability_read
ON private.oauth_guide_versions FOR SELECT TO oauth_api
USING (
  EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_versions.investigation_id
  )
  OR EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_versions.investigation_id
      AND current_setting('oauth.capability_scope', true)='guide'
      AND i.guide_share_token_hash =
        CASE WHEN current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
          THEN decode(current_setting('oauth.capability_hash', true),'hex') END
  )
);

-- API 1 inserts the two server-computed hashes. No SELECT privilege is granted
-- for either hash, and no browser token is stored in JSON or event data.
GRANT INSERT (workspace_token_hash, guide_share_token_hash)
  ON private.oauth_investigations TO oauth_api;

-- This narrow review-state view intentionally retains owner execution because
-- oauth_api has no SELECT privilege on runs.metadata (it contains worker lease
-- capability digests). Scope the view itself to the validated workspace context.
CREATE OR REPLACE VIEW private.oauth_investigation_run_review_state AS
SELECT r.id AS run_id, r.investigation_id, r.metadata->'review_state' AS review_state
FROM private.oauth_investigation_runs r
JOIN private.oauth_investigations i ON i.id=r.investigation_id
WHERE i.workspace_token_hash =
  CASE WHEN current_setting('oauth.capability_scope', true)='workspace'
        AND current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'

COMMIT;

            THEN decode(current_setting('oauth.capability_hash', true),'hex') END
    )
  )
);

CREATE POLICY oauth_events_api_capability_read
ON private.oauth_investigation_events FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigation_runs r
  JOIN private.oauth_investigations i ON i.id=r.investigation_id
  WHERE r.id=oauth_investigation_events.run_id
));

CREATE POLICY oauth_sources_api_capability_read
ON private.oauth_guide_sources FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_guide_sources.investigation_id
));

CREATE POLICY oauth_evidence_api_capability_read
ON private.oauth_evidence_claims FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_evidence_claims.investigation_id
));

CREATE POLICY oauth_tests_api_capability_read
ON private.oauth_test_runs FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_test_runs.investigation_id
));

CREATE POLICY oauth_guides_api_capability_read
ON private.oauth_guide_versions FOR SELECT TO oauth_api
USING (
  EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_versions.investigation_id
  )
  OR EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_versions.investigation_id
      AND current_setting('oauth.capability_scope', true)='guide'
      AND i.guide_share_token_hash =
        CASE WHEN current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
          THEN decode(current_setting('oauth.capability_hash', true),'hex') END
  )
);

-- API 1 inserts the two server-computed hashes. No SELECT privilege is granted
-- for either hash, and no browser token is stored in JSON or event data.
GRANT INSERT (workspace_token_hash, guide_share_token_hash)
  ON private.oauth_investigations TO oauth_api;

-- The review-state view previously ran with owner privileges and could bypass
-- the base-table RLS policy. Force invoker semantics for the API caller.
ALTER VIEW private.oauth_investigation_run_review_state
  SET (security_invoker = true);

COMMIT;

    THEN decode(current_setting('oauth.capability_hash', true),'hex') END;

COMMIT;

            THEN decode(current_setting('oauth.capability_hash', true),'hex') END
    )
  )
);

CREATE POLICY oauth_events_api_capability_read
ON private.oauth_investigation_events FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigation_runs r
  JOIN private.oauth_investigations i ON i.id=r.investigation_id
  WHERE r.id=oauth_investigation_events.run_id
));

CREATE POLICY oauth_sources_api_capability_read
ON private.oauth_guide_sources FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_guide_sources.investigation_id
));

CREATE POLICY oauth_evidence_api_capability_read
ON private.oauth_evidence_claims FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_evidence_claims.investigation_id
));

CREATE POLICY oauth_tests_api_capability_read
ON private.oauth_test_runs FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_test_runs.investigation_id
));

CREATE POLICY oauth_guides_api_capability_read
ON private.oauth_guide_versions FOR SELECT TO oauth_api
USING (
  EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_versions.investigation_id
  )
  OR EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_versions.investigation_id
      AND current_setting('oauth.capability_scope', true)='guide'
      AND i.guide_share_token_hash =
        CASE WHEN current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
          THEN decode(current_setting('oauth.capability_hash', true),'hex') END
  )
);

-- API 1 inserts the two server-computed hashes. No SELECT privilege is granted
-- for either hash, and no browser token is stored in JSON or event data.
GRANT INSERT (workspace_token_hash, guide_share_token_hash)
  ON private.oauth_investigations TO oauth_api;

-- The review-state view previously ran with owner privileges and could bypass
-- the base-table RLS policy. Force invoker semantics for the API caller.
ALTER VIEW private.oauth_investigation_run_review_state
  SET (security_invoker = true);

COMMIT;


COMMIT;

            THEN decode(current_setting('oauth.capability_hash', true),'hex') END
    )
  )
);

CREATE POLICY oauth_events_api_capability_read
ON private.oauth_investigation_events FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigation_runs r
  JOIN private.oauth_investigations i ON i.id=r.investigation_id
  WHERE r.id=oauth_investigation_events.run_id
));

CREATE POLICY oauth_sources_api_capability_read
ON private.oauth_guide_sources FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_guide_sources.investigation_id
));

CREATE POLICY oauth_evidence_api_capability_read
ON private.oauth_evidence_claims FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_evidence_claims.investigation_id
));

CREATE POLICY oauth_tests_api_capability_read
ON private.oauth_test_runs FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_test_runs.investigation_id
));

CREATE POLICY oauth_guides_api_capability_read
ON private.oauth_guide_versions FOR SELECT TO oauth_api
USING (
  EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_versions.investigation_id
  )
  OR EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_versions.investigation_id
      AND current_setting('oauth.capability_scope', true)='guide'
      AND i.guide_share_token_hash =
        CASE WHEN current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
          THEN decode(current_setting('oauth.capability_hash', true),'hex') END
  )
);

-- API 1 inserts the two server-computed hashes. No SELECT privilege is granted
-- for either hash, and no browser token is stored in JSON or event data.
GRANT INSERT (workspace_token_hash, guide_share_token_hash)
  ON private.oauth_investigations TO oauth_api;

-- The review-state view previously ran with owner privileges and could bypass
-- the base-table RLS policy. Force invoker semantics for the API caller.
ALTER VIEW private.oauth_investigation_run_review_state
  SET (security_invoker = true);

COMMIT;

    THEN decode(current_setting('oauth.capability_hash', true),'hex') END;

COMMIT;

            THEN decode(current_setting('oauth.capability_hash', true),'hex') END
    )
  )
);

CREATE POLICY oauth_events_api_capability_read
ON private.oauth_investigation_events FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigation_runs r
  JOIN private.oauth_investigations i ON i.id=r.investigation_id
  WHERE r.id=oauth_investigation_events.run_id
));

CREATE POLICY oauth_sources_api_capability_read
ON private.oauth_guide_sources FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_guide_sources.investigation_id
));

CREATE POLICY oauth_evidence_api_capability_read
ON private.oauth_evidence_claims FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_evidence_claims.investigation_id
));

CREATE POLICY oauth_tests_api_capability_read
ON private.oauth_test_runs FOR SELECT TO oauth_api
USING (EXISTS (
  SELECT 1 FROM private.oauth_investigations i
  WHERE i.id=oauth_test_runs.investigation_id
));

CREATE POLICY oauth_guides_api_capability_read
ON private.oauth_guide_versions FOR SELECT TO oauth_api
USING (
  EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_versions.investigation_id
  )
  OR EXISTS (
    SELECT 1 FROM private.oauth_investigations i
    WHERE i.id=oauth_guide_versions.investigation_id
      AND current_setting('oauth.capability_scope', true)='guide'
      AND i.guide_share_token_hash =
        CASE WHEN current_setting('oauth.capability_hash', true) ~ '^[0-9a-f]{64}$'
          THEN decode(current_setting('oauth.capability_hash', true),'hex') END
  )
);

-- API 1 inserts the two server-computed hashes. No SELECT privilege is granted
-- for either hash, and no browser token is stored in JSON or event data.
GRANT INSERT (workspace_token_hash, guide_share_token_hash)
  ON private.oauth_investigations TO oauth_api;

-- The review-state view previously ran with owner privileges and could bypass
-- the base-table RLS policy. Force invoker semantics for the API caller.
ALTER VIEW private.oauth_investigation_run_review_state
  SET (security_invoker = true);

COMMIT;
