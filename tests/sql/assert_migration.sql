\set ON_ERROR_STOP on
DO $assert$
DECLARE
  v_count integer;
  v_expected text[] := ARRAY[
    'oauth_applications','oauth_evidence_claims','oauth_guide_sources','oauth_guide_versions',
    'oauth_investigation_events','oauth_investigation_runs','oauth_investigation_stage_runs',
    'oauth_investigations','oauth_test_runs'
  ];
  v_actual text[];
BEGIN
  IF current_setting('server_version_num')::integer NOT BETWEEN 170000 AND 179999 THEN
    RAISE EXCEPTION 'Expected PostgreSQL 17.x; got %', current_setting('server_version');
  END IF;
  SELECT array_agg(c.relname ORDER BY c.relname) INTO v_actual
  FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
  WHERE n.nspname='private' AND c.relkind='r' AND c.relname LIKE 'oauth_%';
  IF v_actual IS DISTINCT FROM v_expected THEN RAISE EXCEPTION 'OAuth table inventory mismatch: %',v_actual; END IF;
  SELECT count(*) INTO v_count FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
  WHERE n.nspname='private' AND p.proname LIKE 'oauth_%';
  IF v_count<>5 THEN RAISE EXCEPTION 'Expected five OAuth functions, got %',v_count; END IF;
  SELECT count(*) INTO v_count FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
  WHERE n.nspname='private' AND c.relkind='v' AND c.relname='oauth_investigation_run_review_state';
  IF v_count<>1 THEN RAISE EXCEPTION 'Narrow review-state view missing'; END IF;
  SELECT count(*) INTO v_count FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
  WHERE n.nspname='private' AND c.relkind='r' AND c.relname LIKE 'oauth_%' AND c.relrowsecurity;
  IF v_count<>9 THEN RAISE EXCEPTION 'RLS not enabled on all nine tables: %',v_count; END IF;
  SELECT count(*) INTO v_count FROM pg_policies WHERE schemaname='private' AND tablename LIKE 'oauth_%';
  IF v_count<>30 THEN RAISE EXCEPTION 'Expected 30 OAuth policies after Migration 004, got %',v_count; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='oauth_api' AND rolcanlogin AND NOT rolsuper AND NOT rolbypassrls)
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='oauth_worker' AND rolcanlogin AND NOT rolsuper AND NOT rolbypassrls)
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='oauth_function_owner' AND NOT rolcanlogin AND NOT rolsuper AND NOT rolbypassrls) THEN
    RAISE EXCEPTION 'OAuth role attributes do not match baseline';
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_roles r ON r.oid=p.proowner
    WHERE n.nspname='private' AND p.proname LIKE 'oauth_%' AND r.rolname<>'oauth_function_owner'
  ) THEN RAISE EXCEPTION 'OAuth function owner mismatch'; END IF;
  IF EXISTS (
    SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_roles r ON r.oid=c.relowner
    WHERE n.nspname='private' AND c.relname LIKE 'oauth_%' AND c.relkind='r' AND r.rolname='oauth_function_owner'
  ) THEN RAISE EXCEPTION 'Function owner owns an OAuth table'; END IF;
  IF has_schema_privilege('oauth_function_owner','private','CREATE') THEN
    RAISE EXCEPTION 'Function owner retained CREATE on private';
  END IF;
  IF has_column_privilege('oauth_api','private.oauth_investigation_runs','metadata','SELECT') THEN
    RAISE EXCEPTION 'oauth_api can read protected run metadata';
  END IF;
  IF NOT has_column_privilege('oauth_api','private.oauth_investigation_runs','resume_requests','SELECT')
     OR NOT has_column_privilege('oauth_api','private.oauth_investigation_runs','resume_requests','UPDATE')
     OR NOT has_column_privilege('oauth_api','private.oauth_investigation_runs','status','UPDATE')
     OR NOT has_column_privilege('oauth_api','private.oauth_investigation_runs','execution_mode','UPDATE') THEN
    RAISE EXCEPTION 'API 10 resume column grants are missing';
  END IF;
  IF NOT has_column_privilege('oauth_api','private.oauth_investigations','id','INSERT')
     OR NOT has_column_privilege('oauth_api','private.oauth_investigation_runs','id','INSERT') THEN
    RAISE EXCEPTION 'API 1 generated-ID INSERT grants are missing';
  END IF;
  IF has_column_privilege('oauth_api','private.oauth_applications','id','INSERT')
     OR has_column_privilege('oauth_api','private.oauth_investigations','application_id','UPDATE') THEN
    RAISE EXCEPTION 'oauth_api has canonical application creation/link privileges';
  END IF;
  IF has_table_privilege('oauth_api','private.oauth_investigation_runs','UPDATE')
     OR has_column_privilege('oauth_api','private.oauth_investigation_runs','worker_id','UPDATE')
     OR has_column_privilege('oauth_api','private.oauth_investigation_runs','lease_generation','UPDATE')
     OR has_column_privilege('oauth_api','private.oauth_investigation_runs','metadata','UPDATE') THEN
    RAISE EXCEPTION 'oauth_api has overly broad run UPDATE privileges';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='private' AND table_name='oauth_investigation_runs'
      AND column_name='resume_requests' AND data_type='jsonb' AND is_nullable='NO'
  ) THEN RAISE EXCEPTION 'resume_requests JSONB column missing'; END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE tgname='oauth_runs_resume_requests_append_guard' AND NOT tgisinternal
  ) OR to_regprocedure('private.guard_run_resume_requests_append()') IS NULL THEN
    RAISE EXCEPTION 'API 10 append-only trigger guard missing';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_policies
    WHERE schemaname='private' AND tablename='oauth_investigation_runs'
      AND policyname='oauth_runs_api_resume_update' AND cmd='UPDATE' AND roles @> ARRAY['oauth_api']::name[]
  ) THEN RAISE EXCEPTION 'API 10 resume RLS policy missing'; END IF;
  IF has_any_column_privilege('oauth_api','private.oauth_investigation_events','INSERT')
     OR has_any_column_privilege('oauth_api','private.oauth_investigation_events','UPDATE')
     OR has_any_column_privilege('oauth_api','private.oauth_guide_versions','INSERT')
     OR has_any_column_privilege('oauth_api','private.oauth_guide_versions','UPDATE')
     OR has_any_column_privilege('oauth_worker','private.oauth_investigation_events','INSERT')
     OR has_any_column_privilege('oauth_worker','private.oauth_investigation_events','UPDATE')
     OR has_any_column_privilege('oauth_worker','private.oauth_guide_versions','INSERT')
     OR has_any_column_privilege('oauth_worker','private.oauth_guide_versions','UPDATE') THEN
    RAISE EXCEPTION 'API/worker has direct writes to append-only/immutable tables';
  END IF;
  IF has_table_privilege('anon','private.oauth_investigations','SELECT')
     OR has_table_privilege('authenticated','private.oauth_investigations','SELECT')
     OR has_table_privilege('service_role','private.oauth_investigations','SELECT') THEN
    RAISE EXCEPTION 'Supabase baseline role unexpectedly has OAuth privileges';
  END IF;
  IF NOT has_function_privilege('oauth_worker','private.oauth_claim_next_run(text,integer)','EXECUTE')
     OR NOT has_function_privilege('oauth_api','private.oauth_respond_to_review(uuid,uuid,text,jsonb,text,text)','EXECUTE')
     OR has_function_privilege('oauth_api','private.oauth_claim_next_run(text,integer)','EXECUTE') THEN
    RAISE EXCEPTION 'Function execute grants mismatch';
  END IF;
END
$assert$;
SELECT 'migration assertions passed' AS result;
