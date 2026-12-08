#!/usr/bin/env bash
set -euo pipefail

# PostgreSQL 17 integration test for the actual Python fenced_transaction()
# implementation. Worker A holds its FOR SHARE lock beyond lease expiry. Worker
# B must skip the locked expired run, then reclaim it after A commits.

tmp_dir="$(mktemp -d)"
chmod 700 "$tmp_dir"
run_id=""
pid_a=""
worker_password="ci-only-fence-password"
cleanup() {
  if [[ -n "$pid_a" ]] && kill -0 "$pid_a" 2>/dev/null; then
    kill -TERM "$pid_a" 2>/dev/null || true
    wait "$pid_a" 2>/dev/null || true
  fi
  if [[ -n "$run_id" ]]; then
    investigation_id="$(psql -X -qAt -v ON_ERROR_STOP=1 -c "SELECT investigation_id FROM private.oauth_investigation_runs WHERE id='$run_id'::uuid" 2>/dev/null || true)"
    psql -X -v ON_ERROR_STOP=1 -c "DELETE FROM private.oauth_investigation_runs WHERE id='$run_id'::uuid" >/dev/null 2>&1 || true
    if [[ -n "$investigation_id" ]]; then psql -X -v ON_ERROR_STOP=1 -c "DELETE FROM private.oauth_investigations WHERE id='$investigation_id'::uuid" >/dev/null 2>&1 || true; fi
  fi
  rm -rf "$tmp_dir"
}
trap cleanup EXIT

# Disposable CI-only credential so Python connects as session_user=oauth_worker.
psql -X -v ON_ERROR_STOP=1 -c "ALTER ROLE oauth_worker PASSWORD '$worker_password'" >/dev/null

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

WORKER_DATABASE_URL="postgresql://oauth_worker:$worker_password@\${PGHOST:-localhost}:\${PGPORT:-5432}/\${PGDATABASE:-oauth_validation}" \
WORKER_ID="ci-fenced-lock-a" \
FENCE_SENTINEL="$tmp_dir/locked" \
  python - <<'PY' >"$tmp_dir/worker-a.out" 2>"$tmp_dir/worker-a.err" &
import os
import time
from pathlib import Path

from oauth_investigation_api.worker.lease import WorkerLeaseRepository

repository = WorkerLeaseRepository(
    os.environ["WORKER_DATABASE_URL"],
    os.environ["WORKER_ID"],
    lease_duration_seconds=30,
)
lease = repository.claim_next()
if lease is None:
    raise RuntimeError("synthetic run was not claimed")
print(f"{lease.run_id}|{lease.lease_generation}|{lease.lease_capability}", flush=True)
with repository.fenced_transaction(lease):
    Path(os.environ["FENCE_SENTINEL"]).touch()
    time.sleep(36)
PY
pid_a=$!

for _ in $(seq 1 100); do
  [[ -f "$tmp_dir/locked" ]] && break
  if ! kill -0 "$pid_a" 2>/dev/null; then
    echo "FAIL: Python worker exited before acquiring fenced transaction"
    cat "$tmp_dir/worker-a.err"
    exit 1
  fi
  sleep 0.1
done
if [[ ! -f "$tmp_dir/locked" ]]; then
  echo "FAIL: Python worker did not acquire the protected run lock"
  exit 1
fi

claim_line="$(head -n 1 "$tmp_dir/worker-a.out")"
IFS='|' read -r claimed_run_id generation capability <<<"$claim_line"
if [[ "$claimed_run_id" != "$run_id" || ! "$generation" =~ ^[0-9]+$ || ! "$capability" =~ ^[0-9a-f]{64}$ ]]; then
  echo "FAIL: Python repository returned an invalid worker lease"
  cat "$tmp_dir/worker-a.err"
  exit 1
fi

# Wait until the original 30-second lease has expired while FOR SHARE remains held.
sleep 31
claim_while_locked="$(psql -X -qAt -v ON_ERROR_STOP=1 <<'SQL'
SET SESSION AUTHORIZATION oauth_worker;
SELECT run_id::text
FROM private.oauth_claim_next_run('ci-fenced-lock-b',30);
SQL
)"
if [[ "$claim_while_locked" == "$run_id" ]]; then
  echo "FAIL: another worker reclaimed the run while fenced_transaction held FOR SHARE"
  exit 1
fi

wait "$pid_a"

# Once the Python transaction commits, the expired run must become reclaimable.
claim_after_release="$(psql -X -qAt -F '|' -v ON_ERROR_STOP=1 <<'SQL'
SET SESSION AUTHORIZATION oauth_worker;
SELECT run_id::text,lease_generation::text,lease_capability
FROM private.oauth_claim_next_run('ci-fenced-lock-b',30);
SQL
)"
IFS='|' read -r reclaimed_run_id reclaimed_generation reclaimed_capability <<<"$claim_after_release"
if [[ "$reclaimed_run_id" != "$run_id" || ! "$reclaimed_generation" =~ ^[0-9]+$ ]]; then
  echo "FAIL: run was not reclaimable after fenced transaction ended"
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

echo "PASS: Python fenced_transaction prevented reclaim after expiry; run was reclaimable with a new generation after commit."
