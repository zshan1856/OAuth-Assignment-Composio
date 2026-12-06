#!/usr/bin/env bash
set -euo pipefail

# Disposable PostgreSQL 17 CI only. The lease capability is kept in a private
# temporary file and is never printed or uploaded as an artifact.
tmp_dir="$(mktemp -d)"
trap 'rm -rf "$tmp_dir"' EXIT
chmod 700 "$tmp_dir"

echo "[1/3] Seed one queued run"
run_id="$(psql -X -v ON_ERROR_STOP=1 -At <<'SQL'
WITH app AS (
  INSERT INTO private.oauth_applications(canonical_name,normalized_name,identity_key)
  VALUES ('CI Phase 1I.6.1.5 App','ci phase 1i6 1 5 app','ci:phase1i6-1-5:'||gen_random_uuid())
  RETURNING id
), investigation AS (
  INSERT INTO private.oauth_investigations(application_id,submitted_input)
  SELECT id,'CI concurrent worker claim validation' FROM app
  RETURNING id
)
INSERT INTO private.oauth_investigation_runs(investigation_id,run_number,execution_mode,status)
SELECT id,1,'initial','queued' FROM investigation
RETURNING id;
SQL
)"
test -n "$run_id"

echo "[2/3] Race two independent worker sessions against the same run"
# Session A obtains the row lock and deliberately holds its transaction briefly.
# Session B starts while A owns the lock. Once A commits, B must observe no claimable row.
(
  psql -X -v ON_ERROR_STOP=1 -At >"$tmp_dir/worker-a.out" 2>"$tmp_dir/worker-a.err" <<SQL
BEGIN;
SET SESSION AUTHORIZATION oauth_worker;
SELECT run_id::text || '|' || lease_generation::text || '|' || lease_capability
FROM private.oauth_claim_next_run('ci-worker-a',60);
SELECT pg_sleep(1);
COMMIT;
SQL
) &
pid_a=$!
sleep 0.2
(
  psql -X -v ON_ERROR_STOP=1 -At >"$tmp_dir/worker-b.out" 2>"$tmp_dir/worker-b.err" <<'SQL'
SET SESSION AUTHORIZATION oauth_worker;
SELECT run_id::text
FROM private.oauth_claim_next_run('ci-worker-b',60);
SQL
) &
pid_b=$!
wait "$pid_a"
wait "$pid_b"

claim_line="$(grep -E '^[0-9a-f-]{36}\|[0-9]+\|[0-9a-f]{64}$' "$tmp_dir/worker-a.out" | tail -n 1 || true)"
test -n "$claim_line"
IFS='|' read -r claimed_run_id generation capability <<<"$claim_line"
test "$claimed_run_id" = "$run_id"
if grep -q "$run_id" "$tmp_dir/worker-b.out"; then
  echo "FAIL: worker B also claimed the same run"
  exit 1
fi

claim_count="$(psql -X -v ON_ERROR_STOP=1 -At -c "SELECT claim_count FROM private.oauth_investigation_runs WHERE id='$run_id'")"
owner="$(psql -X -v ON_ERROR_STOP=1 -At -c "SELECT worker_id FROM private.oauth_investigation_runs WHERE id='$run_id'")"
test "$claim_count" = "1"
test "$owner" = "ci-worker-a"
echo "PASS: exactly one claim; worker B received no run"

echo "[3/3] Verify lease fencing rejects a different worker identity"
if psql -X -v ON_ERROR_STOP=1 -At <<SQL >"$tmp_dir/wrong-worker.out" 2>"$tmp_dir/wrong-worker.err"
SET SESSION AUTHORIZATION oauth_worker;
SELECT * FROM private.oauth_renew_run_lease(
  '$run_id'::uuid,'ci-worker-forged',$generation::bigint,'$capability',60
);
SQL
then
  echo "FAIL: wrong worker identity renewed the lease"
  exit 1
fi
if ! grep -q "lease is stale or invalid" "$tmp_dir/wrong-worker.err"; then
  echo "FAIL: renewal failed for an unexpected reason"
  exit 1
fi

echo "PASS: wrong worker identity rejected"
echo "phase1i6_1_5 worker concurrency and lease fencing passed"
