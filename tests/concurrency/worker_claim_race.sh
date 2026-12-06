#!/usr/bin/env bash
set -euo pipefail

# PostgreSQL 17 CI-only concurrent worker-claim smoke test.
tmp_dir="$(mktemp -d)"
run_id=""
cleanup() {
  if [[ -n "$run_id" ]]; then
    psql -X -v ON_ERROR_STOP=1 -c "DELETE FROM private.oauth_investigations WHERE id IN (SELECT investigation_id FROM private.oauth_investigation_runs WHERE id='$run_id'::uuid);" >/dev/null 2>&1 || true
  fi
  rm -rf "$tmp_dir"
}
trap cleanup EXIT

fixture_file="$tmp_dir/run_id"
psql -X -v ON_ERROR_STOP=1 -v fixture_file="$fixture_file" <<'SQL'
INSERT INTO private.oauth_applications(canonical_name,normalized_name,identity_key)
VALUES ('CI Phase 1I.6.1.5 Worker Race','ci phase 1i6 1 5 worker race','ci:phase1i6-1-5-worker-race')
RETURNING id AS app_id \\gset

INSERT INTO private.oauth_investigations(application_id,submitted_input)
VALUES (:'app_id'::uuid,'Synthetic concurrent worker claim validation')
RETURNING id AS investigation_id \\gset

INSERT INTO private.oauth_investigation_runs(investigation_id,run_number,execution_mode,status)
VALUES (:'investigation_id'::uuid,1,'initial','queued')
RETURNING id \\gset

\\o :fixture_file
SELECT id FROM private.oauth_investigation_runs WHERE investigation_id=:'investigation_id'::uuid AND run_number=1;
\\o
SQL

run_id="$(tr -d '[:space:]' < "$fixture_file")"
if [[ ! "$run_id" =~ ^[0-9a-fA-F-]{36}$ ]]; then echo "FAIL: fixture run ID missing"; exit 1; fi

claim_once() {
  local worker="$1"
  psql -X -qAt -v ON_ERROR_STOP=1 -c "SET SESSION AUTHORIZATION oauth_worker; SELECT count(*) FROM private.oauth_claim_next_run('$worker',60);" > "$tmp_dir/$worker.out"
}
claim_once "ci-worker-race-a" & pid_a=$!
claim_once "ci-worker-race-b" & pid_b=$!
wait "$pid_a"
wait "$pid_b"
claims_a="$(tr -d '[:space:]' < "$tmp_dir/ci-worker-race-a.out")"
claims_b="$(tr -d '[:space:]' < "$tmp_dir/ci-worker-race-b.out")"
if [[ $((claims_a + claims_b)) -ne 1 ]]; then echo "FAIL: expected exactly one claim; A=$claims_a B=$claims_b"; exit 1; fi

psql -X -v ON_ERROR_STOP=1 -v run_id="$run_id" <<'SQL'
SELECT 1/(CASE WHEN status='running' AND claim_count=1 AND lease_generation=1
  AND worker_id IN ('ci-worker-race-a','ci-worker-race-b')
  AND lease_expires_at IS NOT NULL AND heartbeat_at IS NOT NULL THEN 1 ELSE 0 END)
FROM private.oauth_investigation_runs WHERE id=:'run_id'::uuid;
SELECT 'worker claim race passed' AS result;
SQL
echo "Concurrent claim result: worker A=$claims_a, worker B=$claims_b"
