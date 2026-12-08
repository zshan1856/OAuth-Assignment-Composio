# Browser Execution Stage Contract

Status: **Phase 2 Stage 6 implementation**. Implements the existing `browser_execution` stage without changing the governing roadmap, database schema, public API, event catalogue, event envelope or published guide contract.

## 1. Responsibility

Stage 6 consumes the latest persisted `test_planning.output.v1` for the same investigation run. It executes only persisted test plans that pass deterministic checks for agent ownership, read-only browser mode, no credentials, no user approval requirement and no provider approval requirement.

It:

1. Validates Stage 5 output version, status and resolved application identity.
2. Reconciles every agent-executable plan with its persisted `oauth_test_runs` row.
3. Revalidates source IDs, URLs, content hashes, official authority, retrieval status and Stage 2 provenance.
4. Opens only cited official public documentation URLs in an ephemeral Playwright Chromium context.
5. Checks whether the exact cited quotation is visible in rendered page text.
6. Captures a bounded evidence excerpt, page title, source URL and browser/network metadata.
7. Persists the actual result and assertions in the existing test row.
8. Leaves human-owned plans in `planned` state for human follow-up.

Stage 6 does not infer that an OAuth requirement is satisfied merely because a quotation is visible. It does not change Stage 4 evidence classifications, resolve semantic contradictions, or claim that OAuth setup or provider configuration has been completed.

## 2. Execution eligibility

An item is executable only when all conditions are true:

- Test type is `documentation_verification` or `evidence_reconciliation`.
- `execution_owner='agent'`.
- `execution_mode='read_only_browser'`.
- `safety_classification='read_only'`.
- `requires_credentials=false`.
- `requires_user_approval=false`.
- `requires_provider_approval=false`.
- At least one source reference and one source claim ID are present.
- The plan exactly matches the persisted `oauth_test_runs.test_plan` record.
- Each source reference matches an official, retrieved source row belonging to the same run and a `documentation_discovery` stage run.
- Every planned source quotation must also be present in the persisted source references of the exact Stage 4 claim IDs attached to that plan.

All other plans remain human-owned or are excluded with a disclosed limitation. A malformed or tampered plan is never upgraded into an executable task.

## 3. Browser and network security

Playwright is the approved browser automation technology. Chromium is launched headlessly for the stage; each test gets a new, isolated browser context.

All browser-originated HTTP requests are intercepted by a BrowserContext route. The route never continues a request to Chromium's network stack. Instead, it:

1. Allows only HTTPS URLs on port 443.
2. Allows only exact hostnames already present in that test's validated official source references.
3. Rejects IP-literal destinations, URL user information and sensitive query parameter names.
4. Allows GET requests only; all other methods are aborted.
5. Fetches each approved request through the existing `fetch_https_url` transport, which validates DNS answers and pins public IP addresses.
6. Restricts redirect destinations to the same per-test hostname allowlist.
7. Follows redirects inside the existing safe transport, validating each destination and rejecting sensitive OAuth/token-like query parameters.
8. Fulfils the original browser request with the bounded final response. It does not return a browser-visible 3xx response: Playwright follows fulfilled redirects without re-running the route handler for the redirect hop, which would bypass the safe transport. The final URL is recorded as evidence metadata.

Additional controls:
- Service workers are blocked so they cannot bypass context request routing.
- WebSockets are denied by a BrowserContext-level route; EventSource, WebRTC and `window.open` are additionally disabled in page initialization.
- Downloads are disabled; no browser credentials, authentication state or cookies are supplied.
- No screenshots, full HTML documents, request headers, cookies or secret values are persisted.
- No links are clicked, no forms are submitted and no provider-console pages are accessed.
- No external OAuth application registration, provider setting, permission, credential or consent action is attempted.

The browser does not receive an unrestricted network path. The existing safe HTTPS transport remains the only outbound HTTP path.

## 4. Bounded execution

The prototype uses the following initial limits. The per-attempt cap allows remaining agent plans to stay planned and be processed in a subsequent Stage 6 attempt; each test receives its own outbound-fetch budget.

| Limit | Value |
|---|---:|
| Agent tests per stage attempt | 4 |
| Requests per test | 24 |
| Response bytes per resource | 1 MiB |
| Total response bytes per test | 4 MiB |
| Outbound fetch budget per test | 30 seconds |
| Main page navigation timeout | 15 seconds |
| Per-test browser wall-clock deadline | 45 seconds |
| Captured visible page text | 60,000 characters |
| Stored evidence excerpt | 500 characters |

When the stage reaches a limit, unexecuted tests remain planned and the output records the limitation. The stage does not silently drop work or mark it as passed.

## 5. Evidence and result interpretation

For every cited source, Stage 6 records:
- Source ID and approved source URL.
- Final URL observed by the safe transport.
- HTTP status and page title.
- Whether the exact cited quotation is visible in rendered body text.
- A short visible-text excerpt around the quotation when present.

The assertion is passed only when the page returns HTTP 200 and the exact normalized quotation is visible. Otherwise the assertion fails and the test row is marked `failed`.

A successful browser assertion means only that the cited text was visible during this inspection. It does not independently establish that the claim is semantically correct, current beyond the observed request, or sufficient to complete OAuth setup. Conflicting and inferred evidence remains in its original Stage 4 classification for later stages and human review.

## 6. Persistence and events

No schema change is required.

For each agent-owned test:
- `planned` transitions to `running` before browser execution.
- The actual outcome is persisted to `execution_result`.
- Assertions are persisted to `assertions`.
- Bounded visible-text evidence is persisted to `artifacts`.
- Browser and network metadata are persisted to `browser_metadata`.
- The final test status is `completed` when all assertions pass, otherwise `failed`.

Stage 6 reuses existing `test.started`, `test.completed`, `test.failed`, `stage.started`, `stage.completed` and `stage.blocked` events. No new event type or envelope field is introduced.

Network/browser work happens outside database transactions. Test state and events are written in short lease-fenced transactions. Stage output is persisted to `oauth_investigation_stage_runs.output_json` using contract version `browser_execution.output.v1`.

The output contains application identity, the Stage 5 stage-run reference, per-test results, limitations, summary counts and the browser safety policy. Human-owned plans remain in `planned` state and are counted separately.

A completed Stage 6 stage means the bounded execution attempt was recorded. It does not mean every assertion passed. The output's `execution_status` is `partial` when a test fails, a plan is excluded, or agent-owned work remains unexecuted.

## 7. Retry and idempotency

- A previously persisted Stage 6 output is returned without repeating browser actions.
- Completed and failed test results from an interrupted attempt are reconstructed from their existing rows.
- If an attempt finishes with agent-owned tests still planned (for example, because the four-test batch limit was reached or the browser runtime was unavailable), a subsequent invocation creates a new Stage 6 attempt and continues with the remaining planned tests.
- A test already marked `running` is resumed only when its corresponding `test.started` event exists.
- Each test-start and terminal event uses a deterministic idempotency key.
- All writes remain fenced by the current worker lease.

## 8. Validation

The phase adds:
- Unit tests for execution eligibility, source reconciliation, URL restrictions and text normalization.
- A real Chromium integration test using a fake in-memory transport. The browser renders a synthetic documentation page while attempted external subresource, popup and POST requests are blocked.
- A dedicated GitHub Actions workflow that installs the pinned Playwright package and Chromium, then runs the Stage 6 policy and browser tests.

No test contacts a real OAuth provider, uses a real provider account or requires live credentials.

## 9. Non-goals

- No new database table, column, callable function, API operation, event type, event-envelope field or investigation stage.
- No full nine-stage orchestration or queue-consumer activation.
- No production deployment, Railway configuration, shared Supabase change or WeWeb change.
- No real OAuth setup, provider account changes, credential handling or consent.
- No browser farm, remote browser-management service, persistent browser profile or screenshot archive.
