#!/usr/bin/env bash
set -euo pipefail

# PostgreSQL 17 CI-only concurrent worker-claim and lease-fencing smoke test.
tmp_dir="$(mktemp -d)"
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
  VALUES ('CI Phase 1I.6.1.5 Worker Race','ci phase 1i6 1 5 worker race','ci:phase1i6-1-5-worker-race')
  ON CONFLICT (identity_key) DO UPDATE SET canonical_name=EXCLUDED.canonical_name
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

claim_once() {
  local worker="$1"
  psql -X -qAt -v ON_ERROR_STOP=1 -c "SET SESSION AUTHORIZATION oauth_worker; SELECT run_id::text || '|' || lease_generation::text || '|' || lease_capability FROM private.oauth_claim_next_run('$worker',60);" > "$tmp_dir/$worker.out"
}
claim_once "ci-worker-race-a" & pid_a=$!
claim_once "ci-worker-race-b" & pid_b=$!
wait "$pid_a"
wait "$pid_b"
claims_a=0; claims_b=0
[[ -s "$tmp_dir/ci-worker-race-a.out" ]] && claims_a=1
[[ -s "$tmp_dir/ci-worker-race-b.out" ]] && claims_b=1
if [[ $((claims_a + claims_b)) -ne 1 ]]; then echo "FAIL: expected exactly one claim; A=$claims_a B=$claims_b"; exit 1; fi
if [[ "$claims_a" -eq 1 ]]; then winner="ci-worker-race-a"; else winner="ci-worker-race-b"; fi
IFS="|" read -r claimed_run_id generation capability < "$tmp_dir/$winner.out"
if [[ "$claimed_run_id" != "$run_id" || ! "$generation" =~ ^[0-9]+$ || ! "$capability" =~ ^[0-9a-f]{64}$ ]]; then echo "FAIL: invalid lease claim payload"; exit 1; fi

# A valid fence renews; a stale generation and wrong capability are rejected.
psql -X -qAt -v ON_ERROR_STOP=1 -c "SET SESSION AUTHORIZATION oauth_worker; SELECT * FROM private.oauth_renew_run_lease('$run_id'::uuid,'$winner',$generation::bigint,'$capability',60);" >/dev/null
bad_capability="$(printf '0%.0s' {1..64})"
for invalid_args in "$((generation + 1))|$capability" "$generation|$bad_capability"; do
  IFS="|" read -r invalid_generation invalid_capability <<< "$invalid_args"
  if psql -X -qAt -v ON_ERROR_STOP=1 -c "SET SESSION AUTHORIZATION oauth_worker; SELECT * FROM private.oauth_renew_run_lease('$run_id'::uuid,'$winner',$invalid_generation::bigint,'$invalid_capability',60);" >"$tmp_dir/invalid.out" 2>&1; then
    echo "FAIL: invalid lease fence unexpectedly renewed"; exit 1
  fi
  if ! grep -q "lease is stale or invalid" "$tmp_dir/invalid.out"; then
    echo "FAIL: invalid lease fence failed for an unexpected reason"; cat "$tmp_dir/invalid.out"; exit 1
  fi
done

psql -X -v ON_ERROR_STOP=1 -v run_id="$run_id" <<'SQL'
SELECT 1/(CASE WHEN status='running' AND claim_count=1 AND lease_generation=1
  AND worker_id IN ('ci-worker-race-a','ci-worker-race-b')
  AND lease_expires_at IS NOT NULL AND heartbeat_at IS NOT NULL THEN 1 ELSE 0 END)
FROM private.oauth_investigation_runs WHERE id=:'run_id'::uuid;
SELECT 'worker claim race and lease fencing passed' AS result;
SQL
echo "Concurrent claim and lease-fencing checks passed; exactly one worker claimed the run."
