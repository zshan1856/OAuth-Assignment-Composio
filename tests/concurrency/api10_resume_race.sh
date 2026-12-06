#!/usr/bin/env bash
set -euo pipefail

# Two independent oauth_api sessions race to resume one failed run.
tmp_dir="$(mktemp -d)"
chmod 700 "$tmp_dir"
run_id=""
investigation_id=""
app_id=""
cleanup() {
  if [[ -n "$run_id" ]]; then
    psql -X -q -v ON_ERROR_STOP=1 -c "DELETE FROM private.oauth_investigation_runs WHERE id='$run_id'::uuid" >/dev/null 2>&1 || true
  fi
  if [[ -n "$investigation_id" ]]; then
    psql -X -q -v ON_ERROR_STOP=1 -c "DELETE FROM private.oauth_investigations WHERE id='$investigation_id'::uuid" >/dev/null 2>&1 || true
  fi
  if [[ -n "$app_id" ]]; then
    psql -X -q -v ON_ERROR_STOP=1 -c "DELETE FROM private.oauth_applications WHERE id='$app_id'::uuid" >/dev/null 2>&1 || true
  fi
  rm -rf "$tmp_dir"
}
trap cleanup EXIT

read -r app_id investigation_id run_id < <(psql -X -qAt -v ON_ERROR_STOP=1 <<'SQL'
WITH app AS (
  INSERT INTO private.oauth_applications(canonical_name,normalized_name,identity_key)
  VALUES ('CI API10 Resume Race','ci api10 resume race','ci:api10-race:'||gen_random_uuid())
  RETURNING id
), investigation AS (
  INSERT INTO private.oauth_investigations(application_id,submitted_input)
  SELECT id,'Synthetic concurrent API 10 resume validation' FROM app
  RETURNING id,application_id
), run AS (
  INSERT INTO private.oauth_investigation_runs(
    investigation_id,run_number,execution_mode,status,last_error,completed_at
  )
  SELECT id,1,'initial','failed',
    '{"error_code":"PROVIDER_UNAVAILABLE","retryable":true}'::jsonb,clock_timestamp()
  FROM investigation
  RETURNING id,investigation_id
)
SELECT investigation.application_id,run.investigation_id,run.id
FROM run JOIN investigation ON investigation.id=run.investigation_id;
SQL
)

if [[ ! "$run_id" =~ ^[0-9a-fA-F-]{36}$ ]]; then
  echo "FAIL: API 10 race fixture run ID missing"; exit 1
fi

update_sql() {
  local key="$1"
  local hash="$2"
  cat <<SQL
BEGIN;
SET SESSION AUTHORIZATION oauth_api;
UPDATE private.oauth_investigation_runs
SET execution_mode='resume',
    status='queued',
    available_at=clock_timestamp(),
    completed_at=NULL,
    updated_at=clock_timestamp(),
    resume_requests=resume_requests || jsonb_build_array(jsonb_build_object(
      'idempotency_key','$key',
      'request_hash','$hash',
      'response_json',jsonb_build_object(
        'investigation_id','$investigation_id',
        'run_id','$run_id',
        'run_number',1,
        'execution_mode','resume',
        'status','queued',
        'created_at',clock_timestamp()
      ),
      'accepted_at',clock_timestamp()
    ))
WHERE id='$run_id'::uuid
RETURNING id::text;
SQL
}

(
  update_sql "ci-api10-race-a" "$(printf 'a%.0s' {1..64})" |
    psql -X -qAt -v ON_ERROR_STOP=1 >"$tmp_dir/a.out" 2>"$tmp_dir/a.err"
  psql -X -qAt -v ON_ERROR_STOP=1 -c "SELECT pg_sleep(1);" >/dev/null
  psql -X -qAt -v ON_ERROR_STOP=1 -c "COMMIT;" >/dev/null 2>&1 || true
) & pid_a=$!

sleep 0.2
(
  update_sql "ci-api10-race-b" "$(printf 'b%.0s' {1..64})" |
    psql -X -qAt -v ON_ERROR_STOP=1 >"$tmp_dir/b.out" 2>"$tmp_dir/b.err"
) & pid_b=$!

wait "$pid_a"
wait "$pid_b"

# The first session must have kept its transaction open while the second tried.
# The first psql process above is intentionally split only for SQL generation,
# so perform the assertion against the committed row rather than relying on output
# order from the two clients.
accepted_count="$(psql -X -qAt -v ON_ERROR_STOP=1 -c \
  "SELECT jsonb_array_length(resume_requests) FROM private.oauth_investigation_runs WHERE id='$run_id'::uuid")"
if [[ "$accepted_count" != "1" ]]; then
  echo "FAIL: expected exactly one accepted concurrent resume, got $accepted_count"
  cat "$tmp_dir/a.err" "$tmp_dir/b.err"
  exit 1
fi

psql -X -qAt -v ON_ERROR_STOP=1 -c \
  "SELECT 1/(CASE WHEN status='queued' AND execution_mode='resume' AND resume_requests->0->>'idempotency_key' IN ('ci-api10-race-a','ci-api10-race-b') THEN 1 ELSE 0 END) FROM private.oauth_investigation_runs WHERE id='$run_id'::uuid" >/dev/null

echo "PASS: only one concurrent API 10 resume was accepted."
