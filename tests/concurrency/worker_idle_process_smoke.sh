#!/usr/bin/env bash
set -euo pipefail

# Default hosted mode must stay alive without DB configuration or queue access.
tmp_dir="$(mktemp -d)"
worker_pid=""
cleanup() {
  if [[ -n "$worker_pid" ]] && kill -0 "$worker_pid" 2>/dev/null; then
    kill -TERM "$worker_pid" 2>/dev/null || true
    wait "$worker_pid" 2>/dev/null || true
  fi
  rm -rf "$tmp_dir"
}
trap cleanup EXIT

env -u WORKER_DATABASE_URL -u WORKER_ID \
  WORKER_ENABLE_INVESTIGATION_PIPELINE=0 \
  WORKER_SMOKE_MODE=0 \
  oauth-investigation-worker >"$tmp_dir/worker.out" 2>"$tmp_dir/worker.err" &
worker_pid=$!

# Package imports can take longer than one second on a cold CI runner.
# Wait for the explicit idle signal, while failing promptly if the process exits.
idle_ready=0
for _ in $(seq 1 20); do
  if grep -q "worker is idle and will not claim jobs" "$tmp_dir/worker.err"; then
    idle_ready=1
    break
  fi
  if ! kill -0 "$worker_pid" 2>/dev/null; then
    echo "FAIL: disabled worker exited instead of remaining idle"
    cat "$tmp_dir/worker.out" "$tmp_dir/worker.err"
    exit 1
  fi
  sleep 0.5
done

if [[ "$idle_ready" -ne 1 ]]; then
  echo "FAIL: idle worker did not report its safe idle state within 10 seconds"
  cat "$tmp_dir/worker.out" "$tmp_dir/worker.err"
  exit 1
fi
if ! kill -0 "$worker_pid" 2>/dev/null; then
  echo "FAIL: worker exited after reporting idle state"
  cat "$tmp_dir/worker.out" "$tmp_dir/worker.err"
  exit 1
fi

kill -TERM "$worker_pid"
if ! wait "$worker_pid"; then
  echo "FAIL: idle worker did not shut down cleanly"
  cat "$tmp_dir/worker.out" "$tmp_dir/worker.err"
  exit 1
fi
worker_pid=""
echo "PASS: disabled worker stayed alive without DB configuration and exited cleanly on SIGTERM."
