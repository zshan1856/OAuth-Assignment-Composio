# Lease Supervisor and Cancellation

Status: **Lease renewal supervision implemented and unit-tested; worker execution remains disabled.**

## Implemented

- `LeaseSupervisor` supervises one already-claimed `WorkerLease` while one asynchronous operation runs.
- Renewal cadence defaults to one third of the configured lease duration. The interval and timeout are validated to remain positive and below the lease duration/renewal interval respectively.
- The synchronous Psycopg repository renewal call runs through `asyncio.to_thread`, so a slow database call does not block the event loop from cancelling the active operation.
- Each renewal has a bounded timeout. Any renewal rejection, exception, or timeout is treated as loss of lease ownership.
- On renewal failure, the supervisor cancels the active operation, waits for its cancellation cleanup, then raises a sanitized `LeaseLostError`. Driver details, DSNs, and capability values are not included in the public error message.
- If cancellation cleanup itself fails, `LeaseLostError.cleanup_failed` is set without exposing the cleanup exception.
- When the operation finishes normally, the heartbeat is cancelled and no further renewal is attempted.
- If the caller cancels the supervisor (for example, process shutdown), both the operation and heartbeat are cancelled and awaited before cancellation propagates.
- A simultaneous completed operation and failed heartbeat is resolved in favour of lease loss.

## Cancellation contract and limits

- Stage handlers must cooperate with asyncio cancellation. They must not suppress `CancelledError` and continue performing work.
- Any subprocesses or separately-created tasks started by a stage must be explicitly terminated/cancelled and awaited during cleanup.
- Python cannot forcibly stop a coroutine that deliberately suppresses cancellation. A future queue consumer must treat non-cooperative stage code as a worker-fatal defect and must not resume that stage.
- Cancelling an `asyncio.to_thread` await cannot stop a synchronous database call already running in its thread. If its timeout expires, that renewal thread may finish later; the supervised operation is nevertheless cancelled and cannot continue. A late successful renewal only extends the lease and does not grant the operation permission to resume.
- The supervisor does not itself prove database RLS behavior or stop an external side effect already accepted by a remote service. Side-effect classification and idempotency remain required for future stage handlers.

## Not enabled / not included

- The worker CLI still refuses to start. No queue loop, claim scheduler, lease supervisor process integration, stage handler, or automatic run recovery is enabled.
- The supervisor does not claim or release leases and does not change the frozen database functions or lease contract.
- No stage/source/event/domain writes, event payload schemas, API routes, schema migrations, tables, columns, functions, event types, event-envelope fields, stages, or guide properties were added.
- No shared Supabase, Railway, credentials, deployment, merge, provider calls, browser automation, or live network tests were performed.

## Validation

- Tests use fake repositories and synthetic in-memory leases; no database or network is contacted.
- Coverage includes normal completion, successful renewal, renewal rejection, renewal timeout, cancellation cleanup failure, and caller/process cancellation.
- These tests verify asyncio orchestration, not live lease/RLS authorization or production process termination.
