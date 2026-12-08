#!/usr/bin/env bash
set -euo pipefail

# PostgreSQL 17 integration test for the worker's protected-write row lock.
# The first worker holds FOR SHARE beyond lease expiry. A second worker must
# skip the locked expired run; after the first transaction commits, the second
# worker must be able to reclaim it with a higher lease generation.

tmp_dir="$(mktemp -d)"
chmod 700 "$tmp_dir"
run_id=""
cleanup() {
  if [[ -n "$run_id" ]]; then
    investigation_id="$(psql -X -qAt -v ON_ERROR_STOP=1 -c "SELECT investigation_id FROM private.oauth_investigation_runs WHERE id='$run_id'::uuid" 2>/dev/null || true)"
    psql -X -v ON_ERROR_STOP=1 -c "DELETE FROM private.oauth_investigation_runs WHERE id='$run_id'::uuid" >/dev/null 2>&1 || true
    if [[ -n "$investigation_id" ]]; then
      psql -X -v ON_ERROR_STOP=1 -c "DELETE FROM private.oauth_investigations WHERE id='$investigation_id'::uuid" >/dev/null 2>&1 || true
    fi
  fi
  rm -rf "$tmp_dir"
}
trap cleanup EXIT

run_id="$(psql -X -qAt -v ON_ERROR_STOP=1 <<'SQL'
WITH app AS (
  INSERT INTO private.oauth_applications(canonical_name,normalized_name,identity_key)
  VALUES ('CI Fenced Transaction Lock','ci fenced transaction lock','ci:fenced-lock:'||gen_random_uuid())
  RETURNING id
), investigation AS (
  INSERT INTO private.oauth_investigations(application_id,submitted_input)
  SELECT id,'Synthetic lease-fenced transaction concurrency validation' FROM app
  RETURNING id
), run AS (
  INSERT INTO private.oauth_investigation_runs(investigation_id,run_number,execution_mode,status)
  SELECT id,1,'initial','queued' FROM investigation
  RETURNING id
)
SELECT id FROM run;
SQL
)"
if [[ ! "$run_id" =~ ^[0-9a-fA-F-]{36}$ ]]; then
  echo "FAIL: fixture run ID missing"
  exit 1
fi

claim_line="$(psql -X -qAt -F '|' -v ON_ERROR_STOP=1 <<'SQL'
SET SESSION AUTHORIZATION oauth_worker;
SELECT run_id::text,lease_generation::text,lease_capability
FROM private.oauth_claim_next_run('ci-fenced-lock-a',30);
SQL
)"
IFS='|' read -r claimed_run_id generation capability <<<"$claim_line"
if [[ "$claimed_run_id" != "$run_id" || ! "$generation" =~ ^[0-9]+$ || ! "$capability" =~ ^[0-9a-f]{64}$ ]]; then
  echo "FAIL: initial worker claim was invalid"
  exit 1
fi

# Keep the protected transaction open beyond the 30-second lease expiry.
psql -X -q -v ON_ERROR_STOP=1 -v run_id="$run_id" -v worker_id="ci-fenced-lock-a" \
  -v generation="$generation" -v capability="$capability" \
  -v sentinel="$tmp_dir/locked" >"$tmp_dir/worker-a.out" 2>"$tmp_dir/worker-a.err" <<'SQL' &
BEGIN;
SET SESSION AUTHORIZATION oauth_worker;
SELECT
  set_config('oauth.run_id', :'run_id', true),
  set_config('oauth.worker_id', :'worker_id', true),
  set_config('oauth.lease_generation', :'generation', true),
  set_config('oauth.lease_capability', :'capability', true);
SELECT id
FROM private.oauth_investigation_runs
WHERE id=:'run_id'::uuid
  AND lease_expires_at > clock_timestamp()
FOR SHARE;
\! touch :sentinel
SELECT pg_sleep(36);
COMMIT;
SQL
pid_a=$!

for _ in $(seq 1 100); do
  [[ -f "$tmp_dir/locked" ]] && break
  if ! kill -0 "$pid_a" 2>/dev/null; then
    echo "FAIL: worker A exited before acquiring the protected run lock"
    cat "$tmp_dir/worker-a.err"
    exit 1
  fi
  sleep 0.1
done
if [[ ! -f "$tmp_dir/locked" ]]; then
  echo "FAIL: worker A did not acquire the protected run lock"
  exit 1
fi

# Wait until the original lease has expired while worker A still holds FOR SHARE.
sleep 31
claim_while_locked="$(psql -X -qAt -v ON_ERROR_STOP=1 <<'SQL'
SET SESSION AUTHORIZATION oauth_worker;
SELECT run_id::text
FROM private.oauth_claim_next_run('ci-fenced-lock-b',30);
SQL
)"
if [[ "$claim_while_locked" == "$run_id" ]]; then
  echo "FAIL: another worker reclaimed the run while the protected transaction held FOR SHARE"
  exit 1
fi

wait "$pid_a"

# Once the protected transaction releases its lock, the expired run is reclaimable.
claim_after_release="$(psql -X -qAt -F '|' -v ON_ERROR_STOP=1 <<'SQL'
SET SESSION AUTHORIZATION oauth_worker;
SELECT run_id::text,lease_generation::text,lease_capability
FROM private.oauth_claim_next_run('ci-fenced-lock-b',30);
SQL
)"
IFS='|' read -r reclaimed_run_id reclaimed_generation reclaimed_capability <<<"$claim_after_release"
if [[ "$reclaimed_run_id" != "$run_id" || ! "$reclaimed_generation" =~ ^[0-9]+$ ]]; then
  echo "FAIL: run was not reclaimable after protected transaction ended"
  exit 1
fi
if (( reclaimed_generation <= generation )); then
  echo "FAIL: lease generation did not advance after reclaim"
  exit 1
fi
if [[ "$reclaimed_capability" == "$capability" ]]; then
  echo "FAIL: lease capability was not rotated after reclaim"
  exit 1
fi

echo "PASS: FOR SHARE prevented reclaim after expiry; run was reclaimable with a new generation after commit."
