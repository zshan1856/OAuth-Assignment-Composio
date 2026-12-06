\set ON_ERROR_STOP on
DO $assert$
DECLARE v_count integer;
BEGIN
  SELECT count(*) INTO v_count FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
  WHERE n.nspname='private' AND c.relname LIKE 'oauth_%' AND c.relkind IN ('r','p','v','m','S','f');
  IF v_count<>0 THEN RAISE EXCEPTION 'OAuth relations remain after rollback: %',v_count; END IF;
  SELECT count(*) INTO v_count FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
  WHERE n.nspname='private' AND p.proname LIKE 'oauth_%';
  IF v_count<>0 THEN RAISE EXCEPTION 'OAuth functions remain after rollback: %',v_count; END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname IN ('oauth_api','oauth_worker','oauth_function_owner')) THEN
    RAISE EXCEPTION 'OAuth roles remain after rollback';
  END IF;
  IF to_regprocedure('private.guard_run_resume_requests_append()') IS NOT NULL THEN
    RAISE EXCEPTION 'API 10 resume trigger function remains after rollback';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname='private')
     OR NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname='extensions')
     OR to_regprocedure('extensions.digest(bytea,text)') IS NULL
     OR to_regprocedure('extensions.gen_random_bytes(integer)') IS NULL THEN
    RAISE EXCEPTION 'Rollback removed a pre-existing schema or extension function';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='anon')
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='authenticated')
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='service_role') THEN
    RAISE EXCEPTION 'Rollback removed a Supabase baseline role stub';
  END IF;
END
$assert$;
SELECT 'rollback assertions passed' AS result;
