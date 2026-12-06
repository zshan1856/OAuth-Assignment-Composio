#!/usr/bin/env bash
set -euo pipefail

# PostgreSQL 17 CI-only deterministic concurrent claim and lease-fencing test.
tmp_dir="$(mktemp -d)"
chmod 700 "$tmp_dir"
run_id=""
cleanup() {
  if [[ -n "$run_id" ]]; then
    investigation_id="$(psql -X -qAt -v ON_ERROR_STOP=1 -c "SELECT investigation_id FROM private.oauth_investigation_runs WHERE id='$run_id'::uuid" 2>/dev/null || true)"
    psql -X -v ON_ERROR_STOP=1 -c "DELETE FROM private.oauth_investigation_runs WHERE id='$run_id'::uuid" >/dev/null 2>&1 || true
    if [[ -n "$investigation_id" ]]; then psql -X -v ON_ERROR_STOP=1 -c "DELETE FROM private.oauth_investigations WHERE id='$investigation_id'::uuid" >/dev/null 2>&1 || true; fi
  fi
  rm -rf "$tmp_dir"
}
trap cleanup EXIT

run_id="$(psql -X -qAt -v ON_ERROR_STOP=1 <<'SQL'
WITH app AS (
  INSERT INTO private.oauth_applications(canonical_name,normalized_name,identity_key)
  VALUES ('CI Phase 1I.6.1.5 Worker Race','ci phase 1i6 1 5 worker race','ci:phase1i6-1-5:'||gen_random_uuid())
  RETURNING id
), investigation AS (
  INSERT INTO private.oauth_investigations(application_id,submitted_input)
  SELECT id,'Synthetic concurrent worker claim validation' FROM app
  RETURNING id
), run AS (
  INSERT INTO private.oauth_investigation_runs(investigation_id,run_number,execution_mode,status)
  SELECT id,1,'initial','queued' FROM investigation
  RETURNING id
)
SELECT id FROM run;
SQL
)"
if [[ ! "$run_id" =~ ^[0-9a-fA-F-]{36}$ ]]; then echo "FAIL: fixture run ID missing"; exit 1; fi

# Session A claims while holding the row lock; session B attempts during that lock.
(
  psql -X -v ON_ERROR_STOP=1 -At >"$tmp_dir/worker-a.out" 2>"$tmp_dir/worker-a.err" <<'SQL'
BEGIN;
SET SESSION AUTHORIZATION oauth_worker;
SELECT run_id::text || '|' || lease_generation::text || '|' || lease_capability
FROM private.oauth_claim_next_run('ci-worker-race-a',60);
SELECT pg_sleep(1);
COMMIT;
SQL
) & pid_a=$!
sleep 0.2
(
  psql -X -v ON_ERROR_STOP=1 -At >"$tmp_dir/worker-b.out" 2>"$tmp_dir/worker-b.err" <<'SQL'
SET SESSION AUTHORIZATION oauth_worker;
SELECT run_id::text FROM private.oauth_claim_next_run('ci-worker-race-b',60);
SQL
) & pid_b=$!
wait "$pid_a"
wait "$pid_b"

claim_line="$(grep -E '^[0-9a-f-]{36}\\|[0-9]+\\|[0-9a-f]{64}$' "$tmp_dir/worker-a.out" | tail -n 1 || true)"
if [[ -z "$claim_line" ]]; then echo "FAIL: worker A did not claim the queued run"; exit 1; fi
IFS='|' read -r claimed_run_id generation capability <<<"$claim_line"
if [[ "$claimed_run_id" != "$run_id" ]]; then echo "FAIL: worker A claimed an unexpected run"; exit 1; fi
if grep -q "$run_id" "$tmp_dir/worker-b.out"; then echo "FAIL: worker B also claimed the same run"; exit 1; fi

# Valid capability succeeds. Stale generation and wrong capability must be rejected.
psql -X -qAt -v ON_ERROR_STOP=1 -c "SET SESSION AUTHORIZATION oauth_worker; SELECT * FROM private.oauth_renew_run_lease('$run_id'::uuid,'ci-worker-race-a',$generation::bigint,'$capability',60);" >/dev/null
bad_capability="$(printf '0%.0s' {1..64})"
for invalid_args in "$((generation + 1))|$capability" "$generation|$bad_capability"; do
  IFS='|' read -r invalid_generation invalid_capability <<<"$invalid_args"
  if psql -X -qAt -v ON_ERROR_STOP=1 -c "SET SESSION AUTHORIZATION oauth_worker; SELECT * FROM private.oauth_renew_run_lease('$run_id'::uuid,'ci-worker-race-a',$invalid_generation::bigint,'$invalid_capability',60);" >"$tmp_dir/invalid.out" 2>&1; then
    echo "FAIL: invalid lease fence unexpectedly renewed"; exit 1
  fi
  if ! grep -q "lease is stale or invalid" "$tmp_dir/invalid.out"; then echo "FAIL: invalid lease fence failed unexpectedly"; cat "$tmp_dir/invalid.out"; exit 1; fi
done

psql -X -qAt -v ON_ERROR_STOP=1 -c "SELECT 1/(CASE WHEN status='running' AND claim_count=1 AND lease_generation=1 AND worker_id='ci-worker-race-a' THEN 1 ELSE 0 END) FROM private.oauth_investigation_runs WHERE id='$run_id'::uuid;" >/dev/null
echo "PASS: exactly one concurrent claim; valid lease renewed; stale generation and wrong capability rejected."
