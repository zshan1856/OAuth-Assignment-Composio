# Phase A.4.2 — Operational and Security Policy Proposal

Status: **Operational/security policy baseline approved on 2026-12-07, with capacity and platform-retention verification explicitly deferred.** Decisions 1–4 and 6–8 are approved as documented below. Decision 5's one-run-per-worker-process starting rule is approved; final replica count and queue saturation cap are deferred until Railway capacity/load testing. Decision 7's 30-day ordinary-log retention target is approved; the actual Railway retention capability and telemetry destination must be verified before configuration. Approval freezes policy only; it does not mean any code, service setting, ingress rule, secret or deployment has been changed.

This proposal preserves the approved nine-table, five-callable-function, eleven-API-operation, nine-stage, 38-event and 14-field persisted event-envelope architecture. It does not authorize a new table, database function, endpoint, deployment or shared Supabase change.

## 1. Current constraints that shape these recommendations

- The prototype currently has no end-user authentication or per-user ownership model.
- API read history is public prototype data. API 8 returns the exact immutable guide JSON.
- WeWeb calls FastAPI only. It does not receive database credentials or worker capabilities.
- API 1's body limit and source-fetch/SSRF controls are already approved in its detailed contract.
- API 10's acceptance path is bounded and returns HTTP 202; investigation execution belongs to the worker.
- PostgreSQL is the durable queue/source of truth. No Redis or other external queue is part of the frozen architecture.
- The repository currently contains migration, docs and test assets; there are no FastAPI or worker producer call sites from which to recover missing event payload schemas.
- API 5 public event redaction is already specified separately. It does not make the whole public read model private.

## 2. Recommended decisions

### 2.1 Rate limiting and abuse protection

**Approved policy (2026-12-07)**
- Enforce limits at the public ingress/WAF layer, not with per-process FastAPI memory counters.
- Use route-specific token buckets keyed by source IP and route; additionally scope API 9/10 limits by review/investigation identifier.
- Approved initial thresholds:
  - API 1 creation: 5 requests/minute/IP, burst 3, plus 25/day/IP.
  - API 9 review response: 10 requests/minute/IP and 5 requests/minute/review.
  - API 10 resume/retry: 5 requests/minute/IP and 3 requests/minute/investigation.
  - Read APIs 2–8: 60 requests/minute/IP.
  - API 11 health: 30 requests/minute/IP.
- Add a global queue saturation guard. Suggested starting threshold: reject new work when more than 100 investigations are queued, using existing `service_unavailable` / HTTP 503 with a bounded retry hint. Confirm actual worker capacity before enabling this threshold.
- Do not store raw client IPs in domain tables. If abuse analysis needs correlation, use a keyed HMAC with a short rotation window in ingress telemetry.

**Approved HTTP contract change (2026-12-07)**
- Add stable code `rate_limited`, HTTP 429, `retryable=true`, to the shared registry and endpoint matrix for APIs 1–11.
- Return an integer `Retry-After` header bounded from 1 to 3,600 seconds. The shared five-field error envelope remains unchanged; the header is not a new envelope field.
- Ingress-generated 429 responses must use the same five-field error envelope and request-ID convention as FastAPI responses.
- This approval records policy only. It does not configure WAF/ingress rules or implement enforcement.

**Not included in this approval**
- The suggested global queue saturation threshold (>100 queued) remains unapproved and must be validated against actual worker capacity. Do not treat it as a rate limit or configure it based on this approval.

### 2.2 CORS and browser origin policy

**Approved policy (2026-12-07)**
- Exact allowed browser origins for the production FastAPI API:
  - `https://oauth-agent-production.weweb.io` — published production WeWeb application.
  - `https://oauth-agent-editor.weweb.io` — WeWeb editor origin, explicitly permitted so the user can test the application in WeWeb preview against the production API.
- These are origins, not full page URLs; do not include trailing slashes, paths, query strings or fragments.
- No wildcard origins.
- Disable credentialed CORS; the prototype does not use browser cookies as API authentication.
- Allow only methods: `GET`, `POST`, `OPTIONS`.
- Allow only request headers: `Content-Type`, `Idempotency-Key`.
- Do not reflect arbitrary Origin values. Unknown origins receive no CORS permission.
- Keep CORS enforcement in FastAPI even if ingress also filters origins.
- CORS is not authentication or authorization. The editor-origin exception permits browser requests from that origin but does not make callers trusted or prevent non-browser clients from calling the API.

**Implementation status:** policy only. FastAPI/ingress CORS configuration and browser preflight/origin tests remain outstanding.

### 2.3 Request and query resource limits

**Approved policy (2026-12-07)**
- API 1: retain the already-approved maximum complete JSON request body of 8 KiB.
- APIs 9 and 10: maximum JSON request body of 16 KiB.
- Reject oversized request bodies before JSON parsing.
- Reject unsupported content types for write requests.
- API 2 `q` parameter: maximum 200 UTF-8 characters.
- API 2 `cursor` parameter: maximum 2 KiB.
- API 2 and API 7 aggregate query string: maximum 4 KiB.
- API 7 uses its already-approved `limit`/`offset` pagination contract, not a cursor. `offset` remains a non-negative integer; no separate maximum offset value is introduced by this policy.
- Keep API 5's existing `limit` range 1–500 and `after_sequence` minimum 0.
- Do not accept file uploads or multipart request bodies for these API operations.
- Reject unknown body fields/query parameters wherever the detailed endpoint contract requires strict input.
- Do not add a default result limit to API 2; its approved unbounded default when `limit` is omitted remains unchanged.

These limits apply at the API boundary and do not change database columns or API response schemas. Implementation and boundary tests remain outstanding.

### 2.4 API database and transaction budgets

**Approved starting budgets (2026-12-07)**

- Database connection timeout: 3 seconds.
- Database lock wait timeout: 2 seconds.
- Statement timeout: 5 seconds for ordinary API queries.
- Write transaction deadline: 10 seconds.
- Ordinary API request deadline: 15 seconds.
- API 10 must perform only bounded preflight/database work, queue/idempotency writes and return HTTP 202 within the request budget; it must not wait for worker execution.
- API 2's approved unbounded default result set remains unchanged. Do not silently add a default limit; use query timeout, response-size monitoring and the existing optional pagination contract. Any change to the unbounded default requires an explicit API contract decision.

These are approved operational targets, not measured production settings. Validate them against PostgreSQL 17 and the actual Railway deployment before configuration. API 1's separately approved 15-second per-request timeout, 60-second cumulative source-fetch budget and 10 MiB response-body cap remain stricter and unchanged.

### 2.5 Worker/provider/browser execution budgets

**Approved starting budgets (2026-12-07)**

- Initial worker lease duration: 120 seconds; renew every 30 seconds. Stop all writes immediately after failed renewal or stale fencing validation.
- Keep the database's existing permitted lease duration range of 30–3,600 seconds.
- OpenAI/provider request timeout: 45 seconds per call; at most 2 retries for clearly transient failures, bounded by a stage-level deadline.
- Browser navigation timeout: 15 seconds; individual browser action timeout: 10 seconds; maximum single test execution: 60 seconds; browser stage budget: 5 minutes.
- Initial maximum wall-clock budget per investigation run: 20 minutes, excluding time awaiting human review.
- API 1 retains its separately approved source-fetch budgets: 15 seconds per request, 60 seconds cumulative and 10 MiB maximum response body.
- Never retry non-idempotent browser side effects automatically. Apply the approved API 10 browser repeatability/cleanup rules.
- Use bounded exponential backoff with jitter for transient provider/network errors; no unbounded retry loops.

A timeout must not cause a stage to be marked complete or a stale worker to publish. These are approved policy budgets; provider latency, lease renewal and timeout/fencing behavior still require implementation-level tests before production enablement.

### 2.6 Concurrency and queue capacity

**Approved baseline (2026-12-07)**

- Preserve the existing one-active-run-per-investigation database invariant.
- One worker process handles at most one claimed investigation run at a time.
- Queue claiming remains transactional through the existing `oauth_claim_next_run` function and `SKIP LOCKED`; no external queue is introduced.
- Monitor queue age, queued count, run duration, lease expirations and provider/browser failure rates.
- Do not allow an unbounded queue; capacity protection must reject new submissions safely when a verified operational limit is reached, using the existing approved service-unavailable response contract.
- Do not add a queue table or new database function.

**Explicitly deferred:** exact worker replica count and global queue saturation threshold. Do not assume two replicas or configure the previously suggested >100 queued threshold until Railway plan/resource limits and synthetic load tests establish safe capacity. The starting per-process concurrency rule is approved; scaling and queue-cap numbers are not.

### 2.7 Secrets provisioning and rotation

**Approved policy (2026-12-07)**

- Store production secrets only in Railway's encrypted service variables/secrets facility or an explicitly approved secrets manager.
- Use separate service scopes and separate database credentials for API (`oauth_api`) and worker (`oauth_worker`).
- Never use Supabase `service_role` as the API or worker credential.
- FastAPI receives only API-required credentials; the worker receives provider and worker-only credentials. Never copy provider secrets into WeWeb or public JSON.
- Never log secret values, authorization headers, cookies, tokens, connection strings or raw secret-manager responses.
- Persist only opaque secret reference/version identifiers in compatibility snapshots, never credential values.
- Rotate DB/provider credentials immediately after personnel changes requiring access removal, suspected exposure, provider revocation or an incident.
- Routine rotation interval: every **90 days**, unless a provider or approved secrets manager requires a shorter interval.
- Verify rotation by proving old credentials stop working and API/worker services reconnect without exposing secrets in logs.

This approves the provisioning and rotation policy, not any actual secret value, Railway variable, credential creation or rotation operation. No production credentials are read or changed by this decision.

### 2.8 Logging, telemetry and retention

**Approved policy baseline (2026-12-07)**

- Use structured logs with request ID, trace ID, investigation/run/stage IDs where appropriate, service/version, duration, outcome and stable error code.
- Do not log full submitted input, scenario text, source URL query strings, source excerpts, evidence claim text, review prompts/answers, guide JSON, raw event payloads, artifact contents/URLs, browser screenshots/traces, provider responses or any secret.
- For URL diagnostics, log normalized hostname and policy outcome only; never userinfo or full query.
- Redact database errors before logging. Raw stack traces, if retained for diagnosis, must remain restricted to protected service telemetry and must never be returned to API clients.
- Ordinary application-log retention target: **30 days**.
- Security audit events may have a separately approved retention period; do not assume they share ordinary application-log retention.
- Do not add personal identifiers or raw IP addresses to the nine domain tables.
- Restrict log and telemetry access to project operators; it must not be publicly accessible.

**Explicitly deferred for verification:** actual Railway log-retention/availability capabilities and the final telemetry destination. Do not configure a retention promise or external telemetry integration until platform capabilities and destination are verified. The 30-day ordinary-log target itself is approved.

### 2.9 Public prototype data warning

**Approved release-safety policy (2026-12-07)**

- Only synthetic/demo investigations may be submitted until a user-ownership/authentication model is designed and implemented.
- Do not submit confidential company data, personal/sensitive information, private source material, real OAuth credentials, cookies, tokens or production account details.
- Display this limitation clearly in the WeWeb submission UI and before sharing guide links.
- Treat guide JSON returned by API 8 as public, including its source references and generated setup content.
- API 5 redaction does not make API 2/3/6–8 private.
- Do not claim investigations or guides are private, tenant-isolated or confidential.

This is a release-safety constraint, not a replacement for a future authentication/ownership design.

## 3. Approval and explicit deferrals (2026-12-07)

The user approved the following operational/security baseline:

1. **Rate limiting and HTTP 429:** route thresholds and shared `rate_limited`/429 contract with bounded `Retry-After`; enforcement remains unconfigured.
2. **CORS:** exact production and WeWeb editor origins; no wildcard or credentialed CORS; FastAPI/ingress enforcement and browser-origin tests remain outstanding.
3. **Request/query resource limits:** API 1 8 KiB; APIs 9/10 16 KiB; API 2 `q` 200 UTF-8 characters; API 2 cursor 2 KiB; API 2/7 aggregate query string 4 KiB. API 7 retains its existing `limit`/`offset` pagination (non-negative integer offset; no cursor). API 2's unbounded default and API 5 pagination remain unchanged.
4. **Timeouts:** approved database/API/provider/browser/worker budgets in §§2.4–2.5. API 1's separately approved stricter fetch budgets remain unchanged.
5. **Concurrency:** one active run per worker process and existing PostgreSQL queue-claiming approach approved. Exact worker replica count and global queue saturation cap deferred pending Railway capacity inspection and synthetic load testing; the >100 queued suggestion is not approved.
6. **Secrets:** Railway encrypted service variables or approved secrets manager; separate `oauth_api`/`oauth_worker` credentials; no `service_role`; routine rotation every 90 days, with immediate rotation after relevant security/access incidents.
7. **Logging:** structured, redacted, operator-restricted logging and 30-day ordinary-log retention target approved. Actual Railway retention capability and telemetry destination deferred until verified. No sensitive payload logging.
8. **Public prototype:** synthetic/demo data only until authentication and per-user ownership exist; UI warning and public-guide assumptions approved.

Approval freezes policy, not implementation. Ingress/WAF rules, FastAPI CORS/body/query enforcement, timeout settings, worker concurrency, secrets provisioning, logging configuration and UI warnings remain to be implemented and tested. Deferred capacity and telemetry-platform details must be verified before selecting deployment values.

## 4. Safe implementation gate

Until the remaining decisions are approved and configured:
- Do not expose public creation/review/resume endpoints to unrestricted production traffic.
- Do not accept confidential or production account data.
- Do not assume CORS is an authentication or abuse-protection mechanism.
- Do not rely on in-memory rate limiting when multiple API replicas may run.
- Do not add tables, functions, endpoints or event types as an operational shortcut.
- Do not change approved API status codes, error registry, SQL grants/RLS or Railway secrets without explicit approval.

## 5. Source and status

Source-grounded constraints are drawn from the current Phase A.4.2 master contract and detailed API 1, API 2–3, API 5, API 6–8, API 10 and error-registry documents. The numeric thresholds and operating defaults approved in §2 are policy targets; they are not currently implemented, configured or validated. Worker replica/queue-capacity numbers and actual Railway telemetry retention/destination remain explicitly deferred for verification.

Related documents:
- `docs/phase_a4_2_implementation_contract_freeze.md`
- `docs/api1_application_identity_contract.md`
- `docs/api5_run_event_history_redaction_contract.md`
- `docs/api10_resume_compatibility_and_artifact_reuse.md`
- `docs/error_registry_http_status_matrix.md`
- `docs/event_payload_contract_matrix.md`
