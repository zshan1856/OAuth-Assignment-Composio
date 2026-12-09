# Anonymous capability access contract — API security revision

Status: **Approved design revision.** The user approved revising the affected API contracts to implement anonymous, token-based access. This document supersedes conflicting public-access statements in the API 1, APIs 2–3, APIs 6–8, API 9 and API 10 contracts. It changes contract requirements only; it does not implement the application changes, apply a migration to shared Supabase, merge a PR, or deploy a service.

## 1. Goals and constraints

- Keep WeWeb calling FastAPI directly from the browser.
- Do not require user accounts, login, Supabase Auth, or a new service.
- Preserve the existing eleven API operations, nine-stage investigation pipeline, nine-table architecture, and five callable `oauth_*` database functions.
- Do not expose one browser user's investigations or guide content to another user.
- Separate management authority from read-only guide sharing.
- Never store raw capability tokens in PostgreSQL, logs, URL paths, URL query parameters, event payloads, or idempotency snapshots.
- The sole exception is the investigation-specific read-only guide-share token, which may temporarily appear in the URL fragment (`#cap=<share-token>`) to support sharing. The guide page must extract the token, remove the fragment from the visible address bar as soon as practical, and retain the token only in transient page memory for the API 6–8 requests. The workspace management token must never appear in any URL.
- Enforce authorization on every resource read/write, including nested run, event, review and guide-version identifiers.

## 2. Capability model

### 2.1 Workspace management capability

The browser creates a cryptographically random 32-byte (256-bit) workspace token using Web Crypto before the first API 1 request. Encode it as unpadded base64url. It is an opaque bearer secret, not a JWT and not a user identity.

The browser sends it as:

```http
Authorization: Bearer <workspace-token>
```

The same workspace token is used for all investigations created in that anonymous workspace. API 1 stores only `SHA-256(raw_token_bytes)` in the existing `private.oauth_investigations.workspace_token_hash BYTEA` column. The value is calculated server-side from the bearer token; it is never trusted from the request body.

The workspace token grants:
- API 2: list only investigations in that workspace.
- APIs 3–5: read details, latest-run/progress and redacted event history for investigations in that workspace.
- API 9: submit a response to a review belonging to an investigation in that workspace.
- API 10: resume/retry a run belonging to an investigation in that workspace.
- API 1: create another investigation in the same workspace.

A token for workspace A must never authorize a resource in workspace B. Every resource lookup must resolve the parent investigation and compare its stored workspace-token hash to the hash of the presented token before returning or mutating data.

### 2.2 Read-only guide-share capability

For each investigation, the browser derives a distinct guide-share token from its workspace token and the API 1 `investigation_id`. This is a deterministic, domain-separated HMAC so that API 1 idempotent replay does not require persisting or recovering a raw token.

Derivation (exact v1 contract):
1. Decode the workspace token from unpadded base64url to its original 32 bytes.
2. Use those 32 bytes as the HMAC-SHA-256 key.
3. HMAC the UTF-8 message `oauth-guide-share:v1:<lowercase-canonical-investigation-uuid>`.
4. Encode the 32-byte HMAC result as unpadded base64url. This is the guide-share token.
5. Store only `SHA-256(guide_share_token_bytes)` in the existing `private.oauth_investigations.guide_share_token_hash BYTEA` column.

The API server performs the same derivation at API 1 creation time. The browser can derive it after receiving the investigation ID. The share token grants only APIs 6–8 for that investigation:
- API 6: published-guide metadata.
- API 7: published guide-version history/metadata.
- API 8: the exact persisted JSONB guide version.

It MUST NOT authorize investigation details, progress, events, review responses, creation, retry, or resume. A share token for one investigation must not authorize another investigation.

Guide-share links use a URL fragment, not a query parameter, e.g. `https://<weweb-guide-route>/<investigation-id>#cap=<share-token>`. The fragment is not sent in HTTP requests or Referer headers. The WeWeb page reads the fragment, removes it from the visible address bar as soon as practical, and sends the token only in the Authorization header. Set `Referrer-Policy: no-referrer`; do not load third-party scripts, analytics, fonts or embeds on a token-bearing guide route. Never put tokens in query strings, path segments, API response bodies, logs, telemetry or browser error reports.

## 3. Token handling and lifecycle

- Generate tokens only with browser Web Crypto `crypto.getRandomValues`; never use `Math.random`.
- Validate strict token encoding and exact decoded length (32 bytes). Reject malformed, padded, wrong-length or non-base64url values.
- Compare token hashes using constant-time comparison where comparison occurs in application code.
- Use SHA-256 only as a lookup fingerprint for uniformly random 256-bit tokens; never accept a user-supplied hash in place of the bearer token.
- Raw workspace tokens and derived share tokens must not be persisted in browser localStorage, IndexedDB, cookies, URL query strings, database JSON, logs or telemetry. For the initial WeWeb implementation, retain the workspace token in tab-scoped session state/sessionStorage only; provide an explicit user-controlled recovery/export path before production. Losing the workspace token means losing access to that workspace.
- The v1 token has no automatic expiry. Its entropy is 256 bits. Revocation is an administrative operation: invalidate the workspace by replacing its `workspace_token_hash` on every investigation in that workspace with a newly generated hash and replace each affected `guide_share_token_hash`; existing guide-share links then stop working. A user-facing rotation/revocation workflow is not part of this contract revision and is a production-readiness limitation that must be addressed before broad public launch.
- Do not log Authorization headers, raw tokens, token hashes, or derived token material. Redact authorization headers at the ASGI boundary before application logging. The API process sanitizes rendered Python LogRecords process-wide before handlers emit them; this includes API, Uvicorn and in-process library loggers. This does not control platform-side Railway telemetry, external log drains, APM agents or collectors that capture request headers outside Python logging. Those sinks must be configured and independently verified to omit or redact Authorization values before production exposure.
- Return the same generic 404 response for a nonexistent resource and a resource outside the presented capability's scope, preventing identifier enumeration.
- Missing or invalid capability: HTTP 401 with stable code `unauthorized`; valid token with insufficient scope: HTTP 404 (same resource-not-found envelope); malformed token encoding: HTTP 401. Do not reveal whether a foreign resource exists.

## 4. API operation authorization matrix

| Operation | Authorization | Scope enforced |
|---|---|---|
| API 1 — create investigation | Workspace management token required | New row is assigned to the token's workspace hash |
| API 2 — list investigations | Workspace management token required | Return only rows with matching `workspace_token_hash` |
| API 3 — investigation detail | Workspace management token required | Path investigation must match token hash |
| API 4 — latest run/progress | Workspace management token required | Resolve run through parent investigation; parent must match token hash |
| API 5 — event history | Workspace management token required | Resolve run through parent investigation; parent must match token hash |
| API 6 — published guide metadata | Guide-share token required | Investigation must match `guide_share_token_hash` and have a published guide |
| API 7 — guide version history | Guide-share token required | Resolve version through parent investigation; parent must match share-token hash |
| API 8 — retrieve guide JSON | Guide-share token required | Resolve version through parent investigation; parent must match share-token hash |
| API 9 — review response | Workspace management token required | Review must belong to the path investigation and that investigation must match token hash |
| API 10 — retry/resume | Workspace management token required | Path investigation and selected latest run must match token hash |
| API 11 — health | Public | No private investigation data or secrets in response |

API 2 is no longer a global public list. It returns only the investigations associated with the presented workspace capability. Existing filters, sorting, pagination and response projection remain, but are applied after the workspace predicate. An omitted limit still means all rows in that one workspace, never all system investigations.

The API 1 creation request body and response shape remain unchanged. The browser supplies the capability in the Authorization header; no raw token is returned by the API or persisted in the creation response snapshot.

## 5. Database and migration requirements

Candidate migration: `007_anonymous_capability_access.sql`.

Add exactly two nullable `BYTEA` columns to the existing `private.oauth_investigations` table:
- `workspace_token_hash`
- `guide_share_token_hash`

Add a check constraint requiring both values to be exactly 32 bytes for every investigation created after the migration. Existing prototype rows may remain NULL during a controlled migration period, but NULL-capability rows MUST NOT be exposed through the browser API after the security cutover. Do not silently assign existing rows to a shared/default workspace.

Add indexes needed for workspace listing and token-hash lookup, including a B-tree index on `workspace_token_hash`. Do not add a table, callable RPC, trigger function exposed as an RPC, event type, or API operation.

RLS and grants must be revised so the FastAPI `oauth_api` role cannot read all investigations merely because it has a broad `USING (true)` policy. The application must set a transaction-local, server-derived capability context only after validating the presented token, or use an equivalently narrow database access pattern. Never accept a caller-controlled workspace hash or capability context. Database policies must fail closed when no validated capability context is present. The worker remains separately authorized through its existing worker role and lease-fenced functions; do not make the worker depend on browser capabilities.

Migration 007 also introduces two narrow private views: `oauth_api_guide_access`, which exposes only investigation IDs matching the transaction-local guide-share capability, and `oauth_api_reject_guide_token`, which reveals only whether a presented management-scope token is actually a guide-share token. Both are owned by `oauth_function_owner` and expose no submitted inputs or token hashes. The existing `oauth_append_event` and `oauth_respond_to_review` SECURITY DEFINER functions keep their signatures but are replaced with capability checks for API callers. The existing review-state view remains owner-executed because API role intentionally lacks SELECT on worker-protected run metadata; its definition is explicitly scoped to the management capability. The existing `oauth_respond_to_review` function keeps its signature but is replaced in migration 007 with an additional workspace-capability check inside its SECURITY DEFINER body. No new callable function is added. Before writing migration 007, validate the exact policy/grant design against the existing nine-table RLS policies, column-level grants, API repository queries and transaction boundaries. Do not assume that application filtering alone replaces database enforcement. Do not alter the five existing callable function signatures.

## 6. API 1 creation and idempotency

1. Require a valid workspace token in Authorization before parsing/processing the create request.
2. Calculate the workspace token hash server-side.
3. Create the investigation, initial run, initial event and creation response snapshot in the existing atomic transaction.
4. Store the workspace token hash and the deterministic guide-share token hash on the investigation row in that same transaction.
5. Include the workspace-token hash in the canonical idempotency request identity. The same Idempotency-Key and same request body under a different workspace token is a conflict, never a replay of another workspace's investigation.
6. Same key + same request hash + same workspace token returns the exact original API 1 response snapshot. Because the browser retains the workspace token and can deterministically derive the guide-share token from the replayed investigation ID, no raw token needs to be stored or returned.
7. Same key + different request hash or different workspace token hash returns HTTP 409.
8. Concurrent creation keeps the existing unique idempotency index and transaction/row-conflict behavior. The losing transaction must verify workspace hash equality before replaying a prior response.

## 7. Required application safeguards

- Centralize bearer parsing, token validation, hashing, scope checking and redaction in one FastAPI dependency/helper; do not implement subtly different token parsing in each router.
- Require Authorization on API 1–10 except API 11. CORS must allow the Authorization header for the approved WeWeb production/editor origins; CORS is not an authorization control.
- Every API 3–10 lookup must scope by parent investigation in the SQL query itself, not fetch globally and filter after returning or serializing.
- API 5 must preserve the existing event-redaction contract after authorization.
- API 7/8 must join guide-version IDs to their parent investigation and verify share-token scope in the same query/transaction.
- API 9 must verify both the path investigation and review ownership before calling the existing `oauth_respond_to_review` function.
- API 10 must verify workspace scope before run selection/locking and preserve the existing resume/retry transaction contract.
- API 2 cursor integrity remains separate from authorization. A cursor is not a capability and must not be usable to cross workspace boundaries. Bind cursor state to the workspace-token hash (or a non-reversible stable fingerprint) as well as the existing sort tuple/filter state.
- Do not put bearer tokens into events, review JSON, run metadata, guide JSON, error details or response snapshots.
- Health checks must not expose DB URLs, environment variables, project identifiers, secrets or private investigation data.

## 8. WeWeb requirements

- Generate a new workspace token only when no workspace token exists for the current anonymous workspace.
- Send it in the Authorization header on API 1–5, 9 and 10.
- Derive the per-investigation guide-share token using the exact algorithm in section 2.2; send it in Authorization on APIs 6–8.
- Never reuse the management token as a guide-share token.
- Keep management token out of guide-share links and guide page state.
- Guide page extracts the token from URL fragment, removes fragment, and calls APIs 6–8 with the read-only token.
- Display a clear recovery warning: there is no account-based recovery. If the workspace token is lost, the workspace cannot be recovered through the public API.
- Do not store tokens in analytics events or client-side error reporting.

## 9. Security test matrix

The PostgreSQL 17 disposable CI and FastAPI test suite must cover:

1. API 1 rejects missing, malformed, padded, wrong-length and invalid bearer tokens.
2. API 1 stores only 32-byte hashes; no raw token appears in rows, snapshots, events or logs.
3. API 1 same-key/same-body/same-token replay is exact; same key with another token is 409; same key with changed body is 409; concurrent replay cannot cross workspaces.
4. API 2 returns only the matching workspace's investigations, including when filters/cursors are supplied; it never returns another workspace's IDs, inputs or status.
5. APIs 3–5 reject foreign investigation/run IDs with the same 404 envelope as nonexistent IDs.
6. API 6–8 accept only the matching guide-share token; reject workspace tokens, foreign share tokens and arbitrary investigation/version IDs.
7. Guide-share token cannot call APIs 1–5, 9 or 10.
8. Workspace token cannot call APIs 6–8 unless separately supplied as the derived share token (the raw workspace token must not be accepted as a share token).
9. API 9 rejects foreign review IDs even when paired with an authorized investigation ID.
10. API 10 rejects foreign investigation/run IDs before any state change; existing retry/resume idempotency and concurrency tests remain green.
11. Cursor replay across workspaces or changed filters is rejected.
12. RLS denies reads without validated transaction-local capability context and prevents caller-controlled context spoofing.
13. Worker claims, lease fencing, stage execution and guide publication continue to work without a browser token.
14. API 11 remains public and reveals no sensitive data.
15. Authorization values are absent from all in-process Python LogRecords, exception output and test snapshots. Verify Railway platform logs, external log drains, traces, APM collectors and telemetry independently because process-level Python redaction cannot control those external sinks.
16. CORS preflight allows Authorization only for the two configured WeWeb origins; a non-allowed origin cannot read responses (while recognizing CORS is not auth).

All tests use synthetic data in disposable PostgreSQL. Passing CI does not prove production network controls or live provider calls.

## 10. Migration and release sequence

Production rollback procedure: see [Production capability rollback runbook](production_capability_rollback_runbook.md). The Migration 007 rollback SQL is for disposable CI baseline restoration only; it restores broad prototype API policies and MUST NOT be executed alone against a live/shared database.
1. Review this contract against all API router/repository implementations, existing migrations 003–006, RLS policies and column-level grants.
2. Implement API contract and migration 007 on a feature branch only.
3. Add tests first for cross-workspace isolation, scope separation, idempotency and RLS.
4. Run the complete PostgreSQL 17 disposable CI suite and existing 469-test baseline (or its current successor).
5. Inspect the generated migration and rollback; verify worker role behavior and no change to callable function signatures.
6. Obtain explicit approval before applying migration 007 to shared Supabase.
7. Obtain explicit approval before merging the PR or deploying FastAPI/WeWeb changes.
8. Keep the API without a public Railway domain until security tests pass and the WeWeb capability flow is ready.

## 11. Known v1 limitations and launch blockers

- Anonymous capability access is bearer-secret security, not identity verification. Anyone who obtains a workspace token can manage that workspace.
- No password reset or account recovery exists. Token loss means loss of workspace access.
- V1 does not include user-facing capability rotation/revocation. An administrative database revocation procedure is required, and user-facing rotation should be implemented before broad public launch.
- Browser XSS can steal a token while the app is open. Keep dependencies minimal, apply a strict Content Security Policy where WeWeb permits, avoid third-party scripts on guide routes, and never expose the management token to shared guide pages.
- A guide-share token grants access to that one published guide and its version history. Treat it as a secret; anyone with the link can read that guide.
- Existing public prototype rows with NULL capability hashes must not be accessible after cutover. They require explicit migration/retirement handling; do not assign them to a shared workspace.
