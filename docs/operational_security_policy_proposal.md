# Phase A.4.2 — Operational and Security Policy Proposal

Status: **Partially approved on 2026-12-07.** Sections 2.1 rate-limit thresholds/HTTP 429 and 2.2 CORS/browser-origin policy are user-approved. All other recommendations remain drafts; their numeric values are not facts recovered from the repository or settings already configured in Railway/WeWeb/Supabase.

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
- API 2 and API 7 `cursor` parameter: maximum 2 KiB.
- API 2 and API 7 aggregate query string: maximum 4 KiB.
- Keep API 5's existing `limit` range 1–500 and `after_sequence` minimum 0.
- Do not accept file uploads or multipart request bodies for these API operations.
- Reject unknown body fields/query parameters wherever the detailed endpoint contract requires strict input.
- Do not add a default result limit to API 2; its approved unbounded default when `limit` is omitted remains unchanged.

These limits apply at the API boundary and do not change database columns or API response schemas. Implementation and boundary tests remain outstanding.

### 2.4 API database and transaction budgets

**Recommended starting defaults**
- Database connection timeout: 3 seconds.
- Lock wait timeout: 2 seconds.
- Statement timeout: 5 seconds for ordinary API queries.
- Write transaction deadline: 10 seconds.
- API request deadline: 15 seconds for ordinary requests.
- API 10 must only validate, write its queue/idempotency state and return 202 inside the request budget; it must not wait for worker execution.
- API 2's approved unbounded default result set is a known resource risk. Do not silently add a default limit; use query timeout, response-size monitoring and the already-approved optional pagination contract. Revisit the unbounded default only through an explicit API contract change.

These values must be load-tested against PostgreSQL 17 and the actual Railway deployment before being treated as production settings.

### 2.5 Worker/provider/browser execution budgets

**Recommendation for initial controlled testing**
- Worker claims one run at a time per worker process.
- Initial lease duration: 120 seconds; renew every 30 seconds; stop all writes immediately after failed renewal or stale fencing validation.
- Keep the database's existing permitted lease duration range of 30–3,600 seconds.
- OpenAI/provider request timeout: 45 seconds per call; at most 2 retries for clearly transient failures, bounded by a stage-level deadline.
- Browser navigation timeout: 15 seconds; individual browser action timeout: 10 seconds; maximum single test execution: 60 seconds; browser stage budget: 5 minutes.
- Initial maximum wall-clock budget per investigation run: 20 minutes, excluding time awaiting human review.
- Respect API 1's stricter source retrieval budgets: 15 seconds per request, 60 seconds cumulative source-fetch budget and 10 MiB response-body cap.
- Never retry non-idempotent browser side effects automatically. Apply the approved API 10 browser repeatability/cleanup rules.
- Use bounded exponential backoff with jitter for transient provider/network errors; no unbounded retry loops.

**Caveat:** These are starting operational limits. Validate provider latency and worker lease behavior with synthetic tests before enabling them. A timeout must not cause a stage to be marked complete or a stale worker to publish.

### 2.6 Concurrency and queue capacity

**Recommendation**
- Preserve the existing one-active-run-per-investigation database invariant.
- One worker process handles at most one claimed run at a time.
- Start with two worker replicas only after synthetic load tests; set global concurrency equal to the actual configured worker capacity.
- Keep queue claiming transactional using the existing `oauth_claim_next_run` function and `SKIP LOCKED`; no external queue.
- Monitor queue age, queued count, run duration, lease expirations and provider/browser failure rates.
- If capacity is reached, reject new submissions safely rather than allowing an unbounded queue. Do not add a queue table or new DB function.

The exact worker replica count and global queue cap must be confirmed against the Railway plan and expected usage before deployment.

### 2.7 Secrets provisioning and rotation

**Recommendation**
- Store production secrets only in Railway's encrypted service variables/secrets facility or an explicitly approved secrets manager.
- Use separate Railway service scopes and separate DB credentials for API (`oauth_api`) and worker (`oauth_worker`).
- Never use Supabase `service_role` as the API or worker credential.
- FastAPI receives only API-required credentials; worker receives provider and worker-only credentials. Do not copy provider secrets into WeWeb or public JSON.
- Never log secret values, authorization headers, cookies, tokens, connection strings or raw secret-manager responses.
- Persist only opaque secret reference/version identifiers in compatibility snapshots, never credential values.
- Rotate DB/provider credentials on personnel change, suspected exposure, provider revocation or incident; establish a documented routine rotation interval before launch.
- Verify rotation by proving old credentials stop working and the worker/API can reconnect without exposing secrets in logs.

No actual Railway secret values, service variables or credentials are read or changed by this proposal.

### 2.8 Logging, telemetry and retention

**Recommendation**
- Use structured logs with request ID, trace ID, investigation/run/stage IDs where appropriate, service/version, duration, outcome and stable error code.
- Do not log full submitted input, scenario text, source URL query strings, source excerpts, evidence claim text, review prompts/answers, guide JSON, raw event payloads, artifact contents/URLs, browser screenshots/traces, provider responses or any secret.
- For URL diagnostics, log normalized hostname and policy outcome only; never userinfo or full query.
- Redact database errors before logging; keep raw stack traces restricted to protected service telemetry and never return them to API clients.
- Suggested retention: 30 days for ordinary application logs; shorter where provider/platform controls allow. Security audit events may have a separately approved retention period.
- Do not add personal identifiers or raw IP addresses to the nine domain tables.
- Ensure logs and telemetry access is restricted to project operators and is not publicly accessible.

**Open input needed before freezing:** confirm Railway log retention/availability and whether an external telemetry service will be used. Do not assume current platform retention.

### 2.9 Public prototype data warning

**Recommendation**
- Keep the current public read model only for synthetic/demo investigations until a user-ownership/authentication model is designed.
- Do not submit confidential company data, personal/sensitive information, private source material, real OAuth credentials, cookies, tokens or production account details.
- Display this limitation clearly in the WeWeb submission UI and before sharing guide links.
- Treat guide JSON returned by API 8 as public, including its source references and generated setup content.
- API 5 redaction does not protect API 2/3/6–8 from the fact that the prototype is public.
- Do not claim that investigations or guides are private, tenant-isolated or confidential.

This is a release-safety constraint, not a replacement for a future authentication/ownership design.

## 3. Decisions requiring explicit user approval

The following decisions materially affect API behavior or production exposure and should not be silently frozen:

1. **Rate limiting:** approved on 2026-12-07. Route thresholds and HTTP 429 `rate_limited` are frozen in `docs/error_registry_http_status_matrix.md`; enforcement remains unconfigured/unimplemented.
2. **CORS:** approved on 2026-12-07. Production allowlist is `https://oauth-agent-production.weweb.io` and the explicitly permitted WeWeb editor/preview origin `https://oauth-agent-editor.weweb.io`; wildcard and credentialed CORS are prohibited. FastAPI/ingress configuration and tests remain outstanding.
3. **Resource limits:** approved on 2026-12-07. API 1 body remains 8 KiB; APIs 9/10 use a 16 KiB JSON body cap; API 2 `q` is limited to 200 UTF-8 characters; API 2/7 cursor to 2 KiB and aggregate query string to 4 KiB. API 5 pagination and API 2's unbounded default result behavior remain unchanged. Enforcement and boundary tests remain outstanding.
4. **Timeouts:** approve the database/API/provider/browser starting budgets or specify alternatives.
5. **Concurrency:** confirm initial worker replica count and global queue saturation cap after checking Railway plan/capacity.
6. **Secrets:** approve Railway service-scoped secrets and separate `oauth_api`/`oauth_worker` credentials; decide routine rotation interval.
7. **Logging:** approve 30-day ordinary log retention and identify actual telemetry/logging destination.
8. **Public prototype:** confirm that only synthetic/demo data may be submitted until authentication and per-user ownership exist.

## 4. Safe implementation gate

Until the remaining decisions are approved and configured:
- Do not expose public creation/review/resume endpoints to unrestricted production traffic.
- Do not accept confidential or production account data.
- Do not assume CORS is an authentication or abuse-protection mechanism.
- Do not rely on in-memory rate limiting when multiple API replicas may run.
- Do not add tables, functions, endpoints or event types as an operational shortcut.
- Do not change approved API status codes, error registry, SQL grants/RLS or Railway secrets without explicit approval.

## 5. Source and status

Source-grounded constraints are drawn from the current Phase A.4.2 master contract and detailed API 1, API 5, API 10 and error-registry documents. Numeric thresholds and operating defaults in §2 are model recommendations for review; they are not currently implemented, configured or validated.

Related documents:
- `docs/phase_a4_2_implementation_contract_freeze.md`
- `docs/api1_application_identity_contract.md`
- `docs/api5_run_event_history_redaction_contract.md`
- `docs/api10_resume_compatibility_and_artifact_reuse.md`
- `docs/error_registry_http_status_matrix.md`
- `docs/event_payload_contract_matrix.md`
