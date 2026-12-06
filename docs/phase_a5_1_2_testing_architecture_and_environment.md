# Phase A.5.1–A.5.2 — Consolidated Testing Architecture, Environments and Isolation

Status: **Proposed testing blueprint.** This document consolidates A.5.1 (Testing Architecture and Boundaries) and A.5.2 (Test Environments and Isolation) into one reviewable deliverable. It defines how the frozen A.4.2 implementation will be validated; it does not claim application code or tests exist, authorize a database migration, modify shared Supabase, merge a pull request, or deploy services.

Primary source contracts:
- `docs/phase_a4_2_implementation_contract_freeze.md`
- `docs/api10_compatibility_implementation_test_plan.md`
- `docs/api1_application_identity_contract.md`
- `docs/api5_run_event_history_redaction_contract.md`
- `docs/api11_health_version_exposure_contract.md`
- `docs/error_registry_http_status_matrix.md`
- `docs/event_payload_contract_matrix.md`
- `docs/operational_security_policy_proposal.md`

## 1. Purpose and governing rules

The objective is to establish a repeatable test system before implementing the FastAPI service and worker. Each test must prove a defined property at the layer that owns it. A passing SQL assertion is not evidence that an HTTP route, worker stage, browser journey or deployed service works.

Non-negotiable rules:

1. Preserve the A.4.2 architecture and frozen counts: 9 database tables, 5 callable database functions, 11 public API operations, 9 investigation stages, 38 event types, 14 persisted event-envelope fields and 18 published-guide root properties.
2. Do not introduce a table, callable database function, public endpoint, event type, investigation stage or persisted event-envelope field through test work.
3. Test the actual application implementation and its real serializers, repositories, transactions and worker paths. Avoid tests that only reconstruct the expected behaviour in test code.
4. Use synthetic data and deterministic fixtures by default. Real third-party accounts, live OAuth authorization, production credentials and production side effects are out of scope for routine CI.
5. Keep tests isolated and repeatable. Tests must not depend on execution order except where an explicit fixture dependency is declared.
6. Validate both success and failure paths, including persisted side effects, transaction rollback, idempotency, concurrency and data leakage.
7. Fail closed when a required compatibility, schema, artifact, freshness or security check is missing or ambiguous.
8. A green test suite is not by itself release approval. Staging, operational, security and release gates remain separate.
9. Preserve the approved endpoint-specific error mapping. In particular API 9 unexpected failures remain HTTP 500; do not add an API 9 HTTP 503 mapping.
10. Capacity thresholds, Railway replica count, queue saturation cap, Railway log-retention capability and telemetry destination remain deferred until platform inspection and synthetic load testing.

## 2. Frozen system under test

The tests validate this architecture, not a replacement architecture:

- WeWeb frontend.
- Python/FastAPI public API service.
- Separate Python worker service.
- Supabase PostgreSQL as durable source of truth and PostgreSQL-backed run queue.
- OpenAI for AI-supported analysis and structured outputs.
- Playwright for browser-based investigation/testing.
- Supabase Broadcast as a UI refresh signal; durable event history remains in PostgreSQL.
- Railway hosting for API and worker services.

The nine stages remain, in order:
1. `application_resolution`
2. `documentation_discovery`
3. `managed_oauth_lookup`
4. `evidence_extraction`
5. `test_planning`
6. `browser_execution`
7. `guide_composition`
8. `guide_validation`
9. `guide_publication`

The database roles remain distinct: `oauth_api`, `oauth_worker`, and the NOLOGIN `oauth_function_owner`. Neither browser nor WeWeb receives database credentials, service-role credentials, worker credentials, lease capabilities, provider secrets or artifact resolver internals. Do not use Supabase `service_role` as a shortcut for either runtime service.

## 3. Testing architecture — layers and responsibilities

| Layer | Primary purpose | Required evidence | Environment |
|---|---|---|---|
| L1 Unit | Validate pure functions, parsing, canonicalization, hashing, schema validators, policy decisions and deterministic transformations | Focused Python test results, edge cases and negative cases | Local and CI |
| L2 API contract | Validate all 11 routes, request models, exact response shapes, status codes, headers, pagination, errors and redaction | FastAPI test-client/HTTP tests against real route and serializer code | Local and CI |
| L3 Database integration | Validate migrations, tables, indexes, RLS, grants, functions, triggers, constraints, transaction boundaries and rollback | Disposable PostgreSQL 17 results | CI |
| L4 API/database integration | Validate repository SQL and API transaction behaviour against PostgreSQL, including persisted effects and rollback | API tests connected to disposable PostgreSQL 17 | CI |
| L5 Worker integration | Validate queue claim, lease renewal/fencing, stage execution, domain writes, event append and failure transitions | Worker tests using disposable PostgreSQL and deterministic provider adapters | CI |
| L6 Concurrency/recovery | Validate duplicate requests, simultaneous claims, lease expiry/rotation, stale-worker rejection, crash recovery, resume/retry and publication reconciliation | Multi-session/process tests with deterministic barriers and persisted-state assertions | CI |
| L7 Security/adversarial | Validate URL/SSRF policy, egress restrictions, access boundaries, input abuse, secret handling, logs and public response redaction | Negative/adversarial tests with controlled network and synthetic secrets | Isolated CI; staging only for approved checks |
| L8 Browser/Playwright | Validate browser orchestration, navigation, test classification, repeatability, egress, cleanup and artifact capture | Browser tests against controlled synthetic websites and isolated browser contexts | Dedicated isolated CI |
| L9 Event/guide integrity | Validate event envelope and known payload schemas, evidence provenance, guide JSON schema, validation metadata, immutable versions and publication | Schema/contract tests plus database persistence assertions | CI |
| L10 End-to-end | Validate complete investigation journeys from API submission through worker execution and published guide | Correlated request/run/event/stage/guide assertions | CI with mocks; staging with controlled integrations |
| L11 Operational/deployment | Validate process startup, installed package version, health/readiness, configuration, API-worker connectivity, graceful shutdown, logs and resource behaviour | Deployment smoke results, health checks and operational evidence | Railway staging |
| L12 Load/capacity | Measure throughput, latency, queue wait, worker saturation, database connection use and resource ceilings | Reproducible synthetic load report; approved capacity thresholds | Isolated load environment; staging only when authorized |

L12 is an explicit addition to the earlier testing outline. It supplies evidence for deferred worker replica and queue-capacity decisions; it does not set those values in advance.

### 3.1 Test design requirements

- Unit tests must cover boundaries, malformed values, Unicode, null/omitted distinctions, canonical JSON, deterministic hashes and rejection of unsupported values.
- API tests must assert exact keys and types, not merely that a response contains a few expected fields. Assert headers such as `Retry-After` where required.
- Database tests must execute against the actual candidate migrations and database roles, not a SQLite substitute.
- Worker tests must execute the actual stage orchestration/repository code with provider/browser dependencies replaced only at explicit adapter boundaries.
- Concurrency tests must use independent database sessions/processes and synchronization barriers; arbitrary sleeps alone are not sufficient proof of a race outcome.
- Security tests must assert that the unsafe operation was prevented and that no forbidden state was persisted.
- End-to-end tests must correlate request ID, investigation ID, run ID, trace ID, stage attempts, event sequence and published guide version where applicable.
- Tests must inspect both response and database state after failure to detect partial writes.
- Time, provider output, source content, browser version, artifact bytes and network responses must be fixed or explicitly controlled for deterministic CI.

## 4. Coverage map against the frozen APIs and contracts

| Area | Existing repository evidence | Required additional application coverage |
|---|---|---|
| API 1 create | SQL smoke covers API-supplied IDs, immutable creation snapshot and application identity permission boundaries | FastAPI request validation, URL classification/policy, exact HTTP response, idempotent replay, concurrent same-key submissions, repository transaction rollback |
| APIs 2–3 reads | SQL smoke covers list/detail projections and restricted run-field access | Actual route filters, pagination, exact JSON projections, empty/missing cases and no leakage |
| API 4 latest run | No dedicated projection test identified in the audited suite | Latest-run selection, stage ordering, null stage status, no-run response and field suppression |
| API 5 events | Database event append/idempotency is exercised; public redaction contract is documented | Real repository explicit-column selection, serializer allowlists, all 38 event types as schemas become available, metadata/artifact/error suppression, pagination and log/Broadcast leakage |
| APIs 6–8 guides | SQL smoke covers guide metadata, history and exact-version projections | HTTP status/shape, schema validation, validation metadata derivation, change summary, exact immutable JSON and not-found cases |
| API 9 reviews | SQL runtime smoke and Python canonicalization tests exist | Actual FastAPI strict models, stored-option validation, exact eight-field response, replay, error mapping, transaction rollback and concurrent first-valid-response behaviour |
| API 10 resume/retry | SQL smoke, concurrency test and documented implementation plan exist | Fingerprint implementation, dependency invalidation, artifact resolver/hash verification, freshness, browser repeatability, API preflight, worker authoritative checks and publication reconciliation |
| API 11 health | Contract exists; no dedicated implementation test identified | Installed package version, liveness/readiness separation, 200/503 exact responses and non-disclosure tests |
| Worker pipeline | SQL runtime smoke exercises lease, event, review, guide and database lifecycle primitives | Actual worker lifecycle, each stage, retries, timeouts, provider adapters, failure routing and graceful shutdown |
| Event taxonomy | SQL candidate validates exact envelope and source-grounded partial invariants | Complete producer-specific payload schemas and tests before each producer path is enabled |

Important event-schema limitation: the A.4.2 source records that 20 of the 38 event types do not yet have complete source-recovered nested payload schemas. Tests must not invent those semantics. Retain the exact envelope and known partial invariants; define and test each missing producer payload against actual implementation and representative fixtures before enabling that producer path.

### 4.1 API 5 redaction assertions

The API 5 test suite must execute the FastAPI repository projection and serializer, not just prove that SQL accepts events. At minimum assert:

- Exactly the approved 14 public envelope keys; nullable values remain explicit null where specified.
- Controlled producer mapping and fixed public version; arbitrary stored producer names/versions never pass through.
- Public `metadata` is exactly `{}`.
- Public `artifact_refs` is exactly `[]`.
- No top-level idempotency key, request hash, lease data, secret, raw error, raw payload or unapproved free-text appears.
- Event-specific payload allowlists are tested for every event type whose semantic schema has been defined.
- Logs, exception telemetry and Broadcast refresh messages do not carry protected event contents.

## 5. Test environments and isolation model

Use five distinct environment classes. Promote tests between environments only when their dependencies and side effects are understood.

### E1 — Local development

Purpose: fast feedback for developers.

Allowed:
- Unit tests, schema tests, API tests using a test application and local/disposable dependencies.
- Mocked OpenAI/provider adapters and deterministic HTTP fixtures.
- Local Playwright against synthetic websites.
- Local disposable PostgreSQL 17 where required.

Rules:
- Use synthetic environment variables and test-only secrets.
- Never point destructive tests at shared Supabase or production.
- Do not commit real credentials, .env files, cookies, browser profiles or generated secret material.
- Local test data must be disposable and clearly namespaced.

### E2 — GitHub Actions disposable PostgreSQL 17

Purpose: authoritative automated database and integration testing.

Existing foundation: the PostgreSQL 17 workflow already creates a disposable service container, applies candidate migrations, runs SQL/Python/concurrency tests, rolls back and verifies baseline restoration.

Extend this foundation rather than replacing it.

Rules:
- Each workflow run receives a fresh database/container or equivalent isolated database.
- Apply only candidate migrations to that disposable instance.
- Run as the intended database roles when validating grants/RLS; use owner privileges only for fixture setup where explicitly required.
- Synthetic fixtures only. No shared Supabase URL, service-role key or production credential is present in this job.
- Always enable fail-fast SQL execution and guaranteed cleanup.
- Rollback tests must verify candidate objects are removed and pre-existing baseline objects/roles remain.
- CI must not use a persistent shared database across parallel jobs unless each job has a separately isolated database/schema and role namespace proven safe.

### E3 — Mocked provider and browser integration environment

Purpose: validate orchestration and browser behaviour without real provider accounts.

Allowed:
- Deterministic fake OpenAI responses behind the provider adapter.
- Controlled documentation sites and mock Composio managed-auth directory responses.
- Synthetic OAuth consent/login pages designed for test flows; no real authorization grants.
- Playwright tests with isolated browser contexts, synthetic identities and disposable storage.
- Simulated timeouts, rate limits, malformed content, redirects and provider failures.

Rules:
- Browser tests must not navigate to real user accounts or perform real third-party side effects.
- Outbound network access is denied by default; explicitly allow only controlled fixture hosts.
- Classify browser tests as read-only, idempotent/retry-safe, cleanup-required or non-repeatable.
- Cleanup-required tests cannot be rerun until cleanup is independently verified.
- Non-repeatable tests must not be automatically repeated.
- Capture only synthetic artifacts; test downloads/screenshots must be isolated and cleaned up.

### E4 — Railway staging

Purpose: verify actual deployed FastAPI and worker processes and their real service-to-service/database configuration.

Allowed only after explicit staging setup and approval:
- Synthetic investigation journeys.
- API/worker connectivity and health/readiness tests.
- Controlled provider integration using dedicated test credentials only if a specific test requires them and the user approves.
- Bounded synthetic load tests after resource limits and cleanup are agreed.

Rules:
- Staging must be distinguishable from production in project/service names, credentials, data and logs.
- Use least-privilege runtime credentials and separate API/worker database identities.
- No Supabase service-role key as a runtime shortcut.
- No production OAuth accounts or real user data.
- Confirm resource limits, concurrency and test cleanup before load tests.
- Health endpoint must not reveal configuration, environment values, hostnames, database details, provider status payloads or internals.
- Do not infer that API health proves worker health; test both processes independently.

### E5 — Shared Supabase / production-like shared infrastructure

Purpose: narrowly scoped verification only when a test cannot be adequately represented by E1–E4.

Default: **not used for routine CI, destructive tests, migrations, load tests or fixture seeding.**

Requires explicit authorization for each material operation:
- Shared schema changes or migration application.
- Destructive cleanup or data reset.
- Tests that create persistent records in shared infrastructure.
- Live provider/OAuth operations.
- Deployment or production-facing checks.

Rules:
- Prefer read-only checks.
- If writes are explicitly authorized, use clearly tagged synthetic records and a documented cleanup plan.
- Never delete or mutate existing user/project records as test cleanup.
- Stop if fixture ownership or cleanup safety is uncertain.
- A test passing in shared Supabase does not replace disposable PostgreSQL CI.

## 6. Credentials, secrets and test-data policy

1. No production secrets in local test files, fixtures, logs, CI output, screenshots, test reports or Git history.
2. Use dedicated CI/staging credentials with the smallest required scope. Prefer mocks over credentials.
3. Provider credentials that affect compatibility are represented only by an opaque stable secret-reference/version identifier; never include secret values in snapshots or fingerprints.
4. Do not expose database credentials, Supabase service-role key, worker credentials, lease capabilities, capability digests or artifact resolver internals to WeWeb/browser clients.
5. Synthetic secrets used for leakage tests must be recognizable dummy values and asserted absent from every public response and captured log.
6. Browser cookies, tokens, local storage and profile directories are ephemeral and must be deleted after the test.
7. CI logs should contain test IDs, correlation IDs and sanitized outcomes, not raw request bodies, source URLs with query strings, provider payloads or secret values.
8. The prototype has no end-user account/ownership model. Tests and documentation must not claim investigation data is private or user-owned.

## 7. Network, URL and browser isolation

The approved API 1 policy is a test requirement, not an already implemented control. Before outbound fetching is enabled, adversarial tests must cover:

- Application name versus URL classification; scheme-less values remain application names.
- Exact input and body boundaries: application input 2,048 characters, scenario description 4,000 characters, JSON body 8 KiB.
- Malformed URLs, prohibited schemes, user information, IPv4/IPv6 literals and non-443 ports.
- DNS answers including mixed public/prohibited answers, DNS rebinding and connection pinning.
- Redirect count (maximum five), per-hop validation, HTTPS downgrade and redirects to private/metadata destinations.
- Browser subresource, popup and download egress.
- 15-second request timeout, 60-second source-fetch budget and 10 MiB response limit.
- Supported content-type allowlisting.
- Redaction of query strings, credentials, private addresses and transport details.

Tests must use controlled DNS/HTTP fixtures or a dedicated network sandbox. Do not test SSRF by probing real internal infrastructure. Network egress should be denied by default and allowlisted to synthetic fixture hosts. Playwright interception alone is not sufficient evidence if the browser/network stack can independently resolve or connect; test the actual egress boundary.

## 8. Test fixture and naming conventions

A.5.3 will define the canonical fixture catalogue. This phase establishes the isolation rules:

- Use synthetic canonical applications and investigations with stable fixture labels.
- Use separate fixture namespaces per test run; do not rely on hard-coded globally unique records.
- Include fixtures for resolved and unresolved application identity, queued/running/failed/needs-review/completed states, pending/resolved reviews, guide versions, event history, valid/corrupt/missing artifacts, legacy stage attempts and expired/rotated leases.
- Include at least two distinct synthetic investigation identities for cross-record isolation tests.
- Keep timestamps, source content, model responses and artifact bytes deterministic or explicitly injected.
- A fixture must declare setup owner, resources created, expected cleanup and whether cleanup is safe to retry.
- Tests must not mutate a fixture shared by parallel tests unless protected by an explicit lock or each test receives its own copy.

Suggested test identifiers: `API01-...`, `API05-REDACT...`, `DB-...`, `WRK-...`, `CONC-...`, `SEC-...`, `E2E-...`, `OPS-...`. These identifiers are test metadata only and do not create new application event types or persisted fields.

## 9. CI execution and promotion policy

Recommended pipeline order:

1. Static checks, formatting, type checks and dependency/security checks.
2. Unit tests and JSON/schema/canonicalization tests.
3. API request/response contract tests.
4. Disposable PostgreSQL 17 migrations, grants/RLS, SQL integration and rollback tests.
5. API/database integration tests.
6. Worker integration and deterministic stage tests.
7. Concurrency, idempotency and recovery tests.
8. Security/adversarial tests, including URL/SSRF and redaction.
9. Isolated Playwright tests.
10. Event/guide validation and publication reconciliation.
11. Mocked end-to-end journeys.
12. Optional staging smoke/load suites behind explicit workflow controls.

Fast deterministic tests should run on every pull request. Slower browser, extended concurrency and bounded load suites may use separate jobs or schedules, but a required release gate must not be silently skipped. CI should publish test summaries and sanitized artifacts with commit SHA, workflow run ID, test ID, environment and outcome.

Do not make a CI job that calls shared Supabase, Railway production, real OAuth accounts or uncontrolled third-party services.

## 10. Failure handling, cleanup and evidence

- Every test must fail visibly and return a non-zero process status when an assertion fails.
- Use transaction rollback or disposable environment teardown wherever possible.
- Cleanup must run even after test failure or cancellation; cleanup failure is itself a failed test outcome.
- Preserve enough sanitized evidence to diagnose failures: test ID, commit SHA, environment, correlation IDs, expected/actual outcome and relevant safe assertion message.
- Do not attach raw provider responses, credentials, cookies, full browser profiles, unredacted traces or private network details to CI artifacts.
- Flaky tests must be quarantined with an owner and explanation; do not repeatedly retry them until green and report success.
- A rerun must use a fresh fixture/environment unless the test explicitly verifies replay/recovery semantics.

## 11. Capacity and operational measurements — explicitly deferred

The testing system must eventually measure API latency, worker throughput, queue wait time, database connection use, memory/CPU, provider rate-limit behaviour and failure recovery under load.

Do not set final worker replica count, queue saturation threshold or capacity limits from assumptions. The A.4.2 contract explicitly defers those values pending Railway capacity inspection and synthetic load testing. Likewise, verify actual Railway log-retention and telemetry capabilities before claiming the 30-day ordinary-log retention target is technically enforced.

## 12. Exit criteria for this consolidated phase

A.5.1–A.5.2 is ready for acceptance when:

- [ ] All test layers and their ownership boundaries are documented.
- [ ] Existing database tests are distinguished from missing application/runtime tests.
- [ ] All 11 APIs and nine stages have explicit coverage ownership.
- [ ] The 20 incomplete event payload schemas are treated as a known gap, not silently invented.
- [ ] Local, disposable PostgreSQL CI, mocked provider/browser, Railway staging and shared-infrastructure boundaries are documented.
- [ ] Credential, synthetic-data, network-egress, browser and cleanup rules are explicit.
- [ ] CI ordering, evidence, failure and promotion rules are defined.
- [ ] Capacity and platform-retention deferrals remain explicit.
- [ ] No frozen architecture count or approved contract has been changed.
- [ ] No shared Supabase modification, merge or deployment has been performed by this documentation phase.

## 13. Next consolidated work

To reduce planning overhead, the remaining A.5 work may also be grouped into cohesive deliverables:

| Consolidated deliverable | Original subphases | Outcome |
|---|---|---|
| A.5.3 — Fixtures and API contract matrix | A.5.3 + A.5.4 | Canonical synthetic fixtures and executable coverage matrix for all 11 APIs |
| A.5.4 — Database, worker and recovery validation plan | A.5.5 + A.5.6 + A.5.7 | Database security/integration, nine-stage worker, concurrency and recovery scenarios |
| A.5.5 — Security, browser and data-integrity plan | A.5.8 + A.5.9 | SSRF/browser adversarial tests, event payload/serializer, evidence and guide integrity |
| A.5.6 — End-to-end, CI and release gates | A.5.10 + A.5.11 + A.5.12 | Full journeys, automated pipeline, operational/load strategy and objective release gates |

Consolidation changes the planning/documentation structure only. It does not remove any required test case, approval boundary or acceptance criterion.

No application code, database migration, shared Supabase change, merge or deployment is authorized by this document.
