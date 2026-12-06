\set ON_ERROR_STOP on
CREATE ROLE anon NOLOGIN;
CREATE ROLE authenticated NOLOGIN;
CREATE ROLE service_role NOLOGIN;
CREATE SCHEMA private AUTHORIZATION CURRENT_USER;
CREATE SCHEMA extensions AUTHORIZATION CURRENT_USER;
CREATE EXTENSION pgcrypto WITH SCHEMA extensions;
DO $assert$
BEGIN
  IF to_regprocedure('extensions.digest(bytea,text)') IS NULL
     OR to_regprocedure('extensions.gen_random_bytes(integer)') IS NULL THEN
    RAISE EXCEPTION 'Required pgcrypto functions are unavailable in extensions schema';
  END IF;
END
$assert$;
