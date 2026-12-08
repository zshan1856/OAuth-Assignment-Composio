#!/usr/bin/env bash
set -euo pipefail

# Disposable PostgreSQL process smoke test. The only registered operation is
# synthetic and waits for SIGTERM; no OAuth stage or external side effect runs.

tmp_dir="$(mktemp -d)"
chmod 700 "$tmp_dir"
run_id=""
worker_pid=""
worker_id="ci-worker-process-smoke"
worker_password="ci-only-worker-password"
cleanup() {
  if [[ -n "$worker_pid" ]] && kill -0 "$worker_pid" 2>/dev/null; then
    kill -TERM "$worker_pid" 2>/dev/null || true
    wait "$worker_pid" 2>/dev/null || true
  fi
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

# The CI database is disposable. Give the dedicated worker login an ephemeral
# password so the process uses a real oauth_worker session_user, not SET ROLE.
psql -X -v ON_ERROR_STOP=1 -c "ALTER ROLE oauth_worker PASSWORD '$worker_password'" >/dev/null

run_id="$(psql -X -qAt -v ON_ERROR_STOP=1 <<'SQL'
WITH app AS (
  INSERT INTO private.oauth_applications(canonical_name,normalized_name,identity_key)
  VALUES ('CI Worker Process Smoke','ci worker process smoke','ci:worker-process:'||gen_random_uuid())
  RETURNING id
), investigation AS (
  INSERT INTO private.oauth_investigations(application_id,submitted_input)
  SELECT id,'Synthetic worker process startup and shutdown validation' FROM app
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
  echo "FAIL: worker process fixture run ID missing"
  exit 1
fi

WORKER_DATABASE_URL="postgresql://oauth_worker:$worker_password@\${PGHOST:-localhost}:\${PGPORT:-5432}/\${PGDATABASE:-oauth_validation}" \
WORKER_ID="$worker_id" \
WORKER_SMOKE_MODE=1 \
WORKER_LEASE_DURATION_SECONDS=30 \
WORKER_POLL_INTERVAL_SECONDS=0.1 \
WORKER_RENEWAL_INTERVAL_SECONDS=1 \
WORKER_RENEWAL_TIMEOUT_SECONDS=0.5 \
  oauth-investigation-worker >"$tmp_dir/worker.out" 2>"$tmp_dir/worker.err" &
worker_pid=$!

# Wait for the real process to claim the synthetic run.
claimed=0
for _ in $(seq 1 100); do
  status="$(psql -X -qAt -v ON_ERROR_STOP=1 -c "SELECT coalesce(status,'')||'|'||coalesce(worker_id,'') FROM private.oauth_investigation_runs WHERE id='$run_id'::uuid")"
  if [[ "$status" == "running|$worker_id" ]]; then
    claimed=1
    break
  fi
  if ! kill -0 "$worker_pid" 2>/dev/null; then
    echo "FAIL: worker process exited before claiming the run"
    cat "$tmp_dir/worker.err"
    exit 1
  fi
  sleep 0.1
done
if [[ "$claimed" -ne 1 ]]; then
  echo "FAIL: worker process did not claim the synthetic run"
  cat "$tmp_dir/worker.err"
  exit 1
fi

initial_heartbeat="$(psql -X -qAt -v ON_ERROR_STOP=1 -c "SELECT extract(epoch FROM heartbeat_at)::bigint FROM private.oauth_investigation_runs WHERE id='$run_id'::uuid")"
renewed=0
for _ in $(seq 1 100); do
  current_heartbeat="$(psql -X -qAt -v ON_ERROR_STOP=1 -c "SELECT extract(epoch FROM heartbeat_at)::bigint FROM private.oauth_investigation_runs WHERE id='$run_id'::uuid")"
  if [[ "$current_heartbeat" =~ ^[0-9]+$ ]] && (( current_heartbeat > initial_heartbeat )); then
    renewed=1
    break
  fi
  if ! kill -0 "$worker_pid" 2>/dev/null; then
    echo "FAIL: worker process exited before a lease heartbeat renewal"
    cat "$tmp_dir/worker.err"
    exit 1
  fi
  sleep 0.1
done
if [[ "$renewed" -ne 1 ]]; then
  echo "FAIL: worker process did not renew its lease"
  cat "$tmp_dir/worker.err"
  exit 1
fi

kill -TERM "$worker_pid"
if ! wait "$worker_pid"; then
  echo "FAIL: worker process did not shut down cleanly"
  cat "$tmp_dir/worker.err"
  exit 1
fi
worker_pid=""

final_state="$(psql -X -qAt -v ON_ERROR_STOP=1 -c "SELECT status||'|'||worker_id||'|'||lease_generation::text FROM private.oauth_investigation_runs WHERE id='$run_id'::uuid")"
if [[ "$final_state" != "running|$worker_id|1" ]]; then
  echo "FAIL: unexpected worker lease state after graceful shutdown: $final_state"
  exit 1
fi

echo "PASS: worker process started, claimed one run, renewed its lease, and shut down cleanly on SIGTERM."
