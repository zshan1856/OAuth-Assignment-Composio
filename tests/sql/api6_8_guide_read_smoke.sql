\set ON_ERROR_STOP on

-- Runs after runtime_smoke.sql in the disposable PostgreSQL 17 database.
-- Fixture setup uses the disposable database owner; API reads run as oauth_api.

CREATE TEMP TABLE ci_guide_context AS
SELECT i.id AS investigation_id,g.source_run_id,g.id AS first_guide_id
FROM private.oauth_investigations i
JOIN private.oauth_guide_versions g ON g.investigation_id=i.id
WHERE i.submitted_input='CI synthetic OAuth runtime validation'
ORDER BY g.version_number LIMIT 1;

DO $fixture$
BEGIN
  IF (SELECT count(*) FROM pg_temp.ci_guide_context)<>1 THEN
    RAISE EXCEPTION 'expected one synthetic guide fixture from runtime smoke test';
  END IF;
END
$fixture$;

INSERT INTO private.oauth_investigation_stage_runs(
  run_id,stage_name,attempt_number,status,input_json,output_json,started_at,completed_at,updated_at
)
SELECT source_run_id,'guide_validation',1,'completed','{}'::jsonb,
       '{"status":"passed","summary":"Synthetic guide validation passed","checks":[{"check":"schema","status":"passed"}]}'::jsonb,
       clock_timestamp()-interval '2 seconds',clock_timestamp(),clock_timestamp()
FROM pg_temp.ci_guide_context;

-- Privileged synthetic fixture only; application roles cannot write immutable guide versions.
INSERT INTO private.oauth_guide_versions(
  investigation_id,source_run_id,version_number,schema_version,guide_json,
  readiness_score,readiness_breakdown,content_hash,published_at,metadata
)
SELECT g.investigation_id,g.source_run_id,2,g.schema_version,
       jsonb_set(jsonb_set(g.guide_json,'{readiness,score}','90'::jsonb,true),
                 '{metadata,guide_version}','2'::jsonb,true),
       90,jsonb_set(g.readiness_breakdown,'{score}','90'::jsonb,true),
       encode(extensions.digest(convert_to(
         jsonb_set(jsonb_set(g.guide_json,'{readiness,score}','90'::jsonb,true),
                   '{metadata,guide_version}','2'::jsonb,true)::text,'UTF8'),'sha256'),'hex'),
       clock_timestamp(),'{}'::jsonb
FROM private.oauth_guide_versions g
JOIN pg_temp.ci_guide_context c ON c.first_guide_id=g.id;

CREATE TEMP TABLE ci_expected_guide AS
SELECT investigation_id,source_run_id,first_guide_id FROM pg_temp.ci_guide_context;
GRANT SELECT ON pg_temp.ci_expected_guide TO oauth_api;

SET SESSION AUTHORIZATION oauth_api;

-- Shared per-version projection used by all three API response shapes.
CREATE TEMP TABLE ci_guide_projection AS
WITH versions AS (
  SELECT g.*,v.output_json AS validation_report,v.completed_at AS validated_at,
         p.version_number AS previous_version_number,p.guide_json AS previous_guide_json
  FROM private.oauth_guide_versions g
  JOIN pg_temp.ci_expected_guide c ON c.investigation_id=g.investigation_id
  LEFT JOIN LATERAL (
    SELECT s.output_json,s.completed_at FROM private.oauth_investigation_stage_runs s
    WHERE s.run_id=g.source_run_id AND s.stage_name='guide_validation'
      AND s.status='completed' AND s.completed_at IS NOT NULL
    ORDER BY s.attempt_number DESC,s.completed_at DESC LIMIT 1
  ) v ON true
  LEFT JOIN LATERAL (
    SELECT old.version_number,old.guide_json FROM private.oauth_guide_versions old
    WHERE old.investigation_id=g.investigation_id AND old.version_number<g.version_number
    ORDER BY old.version_number DESC LIMIT 1
  ) p ON true
)
SELECT *,
  CASE WHEN previous_version_number IS NULL THEN
    jsonb_build_object('kind','initial','previous_version_number',NULL,
      'changed_sections',to_jsonb(ARRAY(SELECT key FROM jsonb_object_keys(guide_json) AS s(key)
        WHERE key<>'metadata' ORDER BY key)))
  ELSE jsonb_build_object('kind','revision','previous_version_number',previous_version_number,
      'changed_sections',to_jsonb(ARRAY(SELECT key FROM jsonb_object_keys(guide_json) AS s(key)
        WHERE key<>'metadata' AND guide_json->key IS DISTINCT FROM previous_guide_json->key ORDER BY key)))
  END AS change_summary
FROM versions;

CREATE TEMP TABLE ci_api6 AS
SELECT jsonb_build_object(
  'investigation_id',investigation_id,'guide_version_id',id,'version_number',version_number,
  'schema_version',schema_version,'guide_status','published','readiness_score',readiness_score,
  'readiness_breakdown',readiness_breakdown,'content_hash',content_hash,'published_at',published_at,
  'validated_at',validated_at,'validation_report',validation_report,'change_summary',change_summary
) AS response
FROM pg_temp.ci_guide_projection ORDER BY version_number DESC LIMIT 1;

DO $api6$
DECLARE v jsonb;
BEGIN
  SELECT response INTO v FROM pg_temp.ci_api6;
  IF (SELECT count(*) FROM jsonb_object_keys(v))<>12 OR v->>'guide_status'<>'published'
     OR (v->>'version_number')::integer<>2 OR v->>'validated_at' IS NULL
     OR v#>>'{validation_report,status}'<>'passed'
     OR v#>>'{change_summary,kind}'<>'revision'
     OR v#>'{change_summary,changed_sections}'<>'["readiness"]'::jsonb THEN
    RAISE EXCEPTION 'API 6 metadata projection mismatch: %',v;
  END IF;
END
$api6$;

CREATE TEMP TABLE ci_api7 AS
WITH page AS (
  SELECT * FROM pg_temp.ci_guide_projection ORDER BY version_number DESC LIMIT 20 OFFSET 0
)
SELECT jsonb_build_object(
  'investigation_id',(SELECT investigation_id FROM pg_temp.ci_expected_guide),
  'versions',coalesce((SELECT jsonb_agg(jsonb_build_object(
    'guide_version_id',id,'version_number',version_number,'schema_version',schema_version,
    'guide_status','published','readiness_score',readiness_score,'readiness_breakdown',readiness_breakdown,
    'content_hash',content_hash,'published_at',published_at,'validated_at',validated_at,
    'validation_report',validation_report,'change_summary',change_summary
  ) ORDER BY version_number DESC) FROM page),'[]'::jsonb),
  'pagination',jsonb_build_object('limit',20,'offset',0,
    'total',(SELECT count(*) FROM pg_temp.ci_guide_projection),
    'has_more',((SELECT count(*) FROM pg_temp.ci_guide_projection)>20))
) AS response;

DO $api7$
DECLARE v jsonb;
BEGIN
  SELECT response INTO v FROM pg_temp.ci_api7;
  IF (SELECT count(*) FROM jsonb_object_keys(v))<>3 OR jsonb_array_length(v->'versions')<>2
     OR v#>>'{versions,0,version_number}'<>'2' OR v#>>'{versions,1,version_number}'<>'1'
     OR v#>>'{versions,1,change_summary,kind}'<>'initial'
     OR (v#>>'{pagination,total}')::integer<>2 OR (v#>>'{pagination,has_more}')::boolean THEN
    RAISE EXCEPTION 'API 7 history projection mismatch: %',v;
  END IF;
END
$api7$;

CREATE TEMP TABLE ci_api8 AS
SELECT jsonb_build_object(
  'investigation_id',investigation_id,'guide_version_id',id,'source_run_id',source_run_id,
  'version_number',version_number,'schema_version',schema_version,'guide_status','published',
  'readiness_score',readiness_score,'readiness_breakdown',readiness_breakdown,
  'content_hash',content_hash,'published_at',published_at,'validated_at',validated_at,
  'validation_report',validation_report,'change_summary',change_summary,'guide_json',guide_json
) AS response
FROM pg_temp.ci_guide_projection
WHERE id=(SELECT first_guide_id FROM pg_temp.ci_expected_guide);

DO $api8$
DECLARE v jsonb;
BEGIN
  SELECT response INTO v FROM pg_temp.ci_api8;
  IF (SELECT count(*) FROM jsonb_object_keys(v))<>14 OR jsonb_typeof(v->'guide_json')<>'object'
     OR (SELECT count(*) FROM jsonb_object_keys(v->'guide_json'))<>18
     OR v#>>'{guide_json,metadata,guide_version}'<>'1'
     OR v->>'guide_status'<>'published' OR v#>>'{validation_report,status}'<>'passed' THEN
    RAISE EXCEPTION 'API 8 exact-version projection mismatch: %',v;
  END IF;
END
$api8$;

DO $readonly$
BEGIN
  IF has_any_column_privilege('oauth_api','private.oauth_guide_versions','INSERT')
     OR has_any_column_privilege('oauth_api','private.oauth_guide_versions','UPDATE')
     OR has_any_column_privilege('oauth_api','private.oauth_investigation_stage_runs','INSERT')
     OR has_any_column_privilege('oauth_api','private.oauth_investigation_stage_runs','UPDATE') THEN
    RAISE EXCEPTION 'oauth_api unexpectedly has guide/stage write privileges';
  END IF;
END
$readonly$;

RESET SESSION AUTHORIZATION;
SELECT 'API 6–8 guide metadata smoke tests passed' AS result;
