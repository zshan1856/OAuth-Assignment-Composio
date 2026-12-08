# Worker Lease Foundation

Status: **Lease repository primitives and mocked contract tests added. Production worker remains disabled.**

## Implemented in this increment

- WorkerLeaseRepository calls only the existing private.oauth_claim_next_run and private.oauth_renew_run_lease functions.
- The repository requires a dedicated worker DSN and stable worker ID. It does not fall back to the API DSN, use service_role, or escalate with SET ROLE.
- Claim results are checked against the frozen response shape and execution-mode/lease bounds.
- The raw one-time capability is held only in an in-memory WorkerLease object and excluded from its string representation.
- Renewal passes the exact run ID, worker ID, lease generation and raw capability back to the existing renewal function. Database rejection is propagated; the repository does not retry or hide stale/expired lease errors.
- fenced_transaction() sets the four existing RLS context values with transaction-local set_config(..., true): oauth.run_id, oauth.worker_id, oauth.lease_generation, and oauth.lease_capability.
- Database RLS remains authoritative. GUC values alone are not treated as authority.
- The helper is for short database transactions only. Never hold a transaction open while doing DNS, HTTP, browser, provider or AI work. Network work must happen outside the DB transaction, followed by a fresh short fenced transaction for the resulting write.

## Deliberately not enabled

- The worker CLI still refuses to start. This increment does not register a queue-processing loop or stage handler.
- No stage is claimed and then abandoned by an incomplete handler.
- No stage rows, source rows, events or other domain records are written.
- No event producer payload schema is invented. The checked-in event contract has incomplete semantic schemas for 20 event types; this increment emits no events.
- No source-discovery fetch is initiated. The pipeline's application_resolution stage precedes documentation_discovery, and that stage handler is not implemented.
- No Playwright/browser execution, provider/Composio calls, artifact persistence, or guide generation.
- No schema, migration, table, function, endpoint, event type, event-envelope field, stage or guide property changes.
- No shared Supabase, Railway, credentials, deployment or production network changes.

## Validation boundary

- Unit tests mock psycopg connections and assert the exact existing function calls, returned lease validation, secret-safe repr, propagation of renewal rejection, and transaction-local GUC setup.
- These tests do not authenticate to PostgreSQL as oauth_worker and do not prove live RLS behavior.
- Existing disposable PostgreSQL 17 CI continues to apply the candidate migrations and run the current database/concurrency smoke tests. Live Supabase access remains out of scope.

## Next safe integration boundary

Before registering the worker loop, add a lease supervisor that renews at a bounded interval and cancels in-flight work immediately on renewal failure. Then implement and test the first application_resolution stage using source-grounded application identity rules. Only after that should documentation_discovery call fetch_https_url outside database transactions, with a shared SourceFetchBudget for the stage and short fenced transactions for source/event persistence. Do not wire Playwright until browser-level and network-level egress controls are in place.
