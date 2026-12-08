# W1 — Lease-Fenced Worker Runtime Status

**Status:** A sequential worker runtime and opt-in synthetic process smoke mode are implemented in the W1 draft stack. Production execution remains disabled.

## Implemented

- `WorkerRuntime` polls using the dedicated worker repository and claims through the existing `private.oauth_claim_next_run` function.
- It processes at most one claimed run at a time and supervises the operation with the existing `LeaseSupervisor`.
- Claim polling is interruptible through the worker shutdown event.
- The worker executable runs only when `WORKER_SMOKE_MODE=1`. Without that explicit flag, it exits non-zero and does not claim work.
- Smoke mode registers only a synthetic operation that waits for process shutdown. It performs no stage work, provider calls, browser actions, or domain writes.
- SIGINT/SIGTERM is routed through the lifecycle primitive; active work and heartbeat tasks are cancelled and awaited.
- Worker settings use only `WORKER_DATABASE_URL`; they never fall back to the API DSN.
- The dedicated worker process test uses an ephemeral PostgreSQL 17 CI database and a disposable password for the `oauth_worker` login.
- The lease-fenced transaction now locks the active run row with `FOR SHARE` after validating its current expiry using `clock_timestamp()`.

## Validation added

- Unit tests cover sequential single-active-run behavior, shutdown cancellation, and no claims after shutdown.
- PostgreSQL integration test holds a protected run-row lock beyond lease expiry, verifies a competing claim skips that run, then verifies it becomes reclaimable after the lock is released.
- Process smoke test starts the actual worker entry point, confirms a real `oauth_worker` session claims a synthetic run, observes a heartbeat renewal, sends SIGTERM, and requires a clean process exit.

## Explicit limits

- The smoke operation is not an OAuth stage handler and does not mark the run complete. The fixture is removed by the disposable CI test after process shutdown; in a real runtime, a lease left active on shutdown will become reclaimable after expiry.
- No production queue processing is enabled. The nine stage handlers, stage-level recovery/artifact semantics, browser execution controls, and run completion/failure transitions remain unimplemented.
- The worker's synchronous claim runs in a thread with the repository's bounded database connection timeout. A claim call already in flight during process shutdown may complete in its thread; the run then remains fenced by its lease and is reclaimable after expiry.
- No shared Supabase changes, secret provisioning, Railway configuration, deployment, or worker activation were performed.

## Required before production worker activation

1. Implement and validate the nine stage handlers against the frozen stage contracts.
2. Add stage-level checkpoint, artifact reuse/revalidation, external side-effect idempotency, and recovery rules.
3. Add browser/container egress enforcement beyond the safe HTTP transport.
4. Validate worker shutdown and crash recovery under disposable PostgreSQL integration tests.
5. Obtain explicit approval before provisioning a live worker credential or deploying any worker service.
