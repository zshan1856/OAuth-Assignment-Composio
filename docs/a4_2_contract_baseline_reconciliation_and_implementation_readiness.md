# A.4.2 — Contract Baseline Reconciliation and Implementation Readiness

**Status:** Documentation-only reconciliation of the approved contract baseline and its outstanding implementation/validation gates.  
**Baseline commit:** `1a72821499e99036f85a2f030caf67d1d8051509` (A.5.6 branch).  
**Scope:** Clarifies what is approved, what is implemented and evidenced, what remains open, and the consolidated execution sequence.

> This document does not close or freeze Phase A.4.2. It does not implement application code, change migrations/schema/contracts, access shared Supabase, provision or rotate credentials, configure Railway, deploy, merge, or authorize production release.

## 1. Executive status

The architecture and behavioural contract decisions recorded in the A.4.2 work are approved as the implementation baseline. The implementation and validation work required to formally close A.4.2 is not complete.

These are different states:

| Term | Meaning | Current position |
|---|---|---|
| **Contract baseline approved** | The documented architecture, API behaviour, database boundaries, security decisions and operational constraints may guide implementation | Approved decisions 1–8 are recorded in the A.4.2 review draft |
| **A.4.2 formally closed/frozen** | Mandatory implementation and validation gates are complete, or an item is explicitly deferred under an approved constraint without weakening required safety gates | **Open** |
| **A.5 planning prepared** | Test architecture, fixtures, validation plans and release gates are documented | A.5.1–A.5.6 planning documents exist |
| **A.5 runtime validation passed** | The actual API, worker, browser, artifact and E2E paths have been implemented and tested with appropriate evidence | **Not demonstrated** |

The A.5.1–A.5.6 planning documents have already been drafted in the repository. However, the source A.4.2 contract §17 states that the A.4.2 closure requirements must be met before Phase A.5 testing strategy begins. This creates a sequencing distinction that must not be silently reinterpreted:

- Treat the existing A.5.1–A.5.6 documents as preparatory planning/reference drafts until A.4.2 is formally frozen.
- Do not represent formal A.5 execution or its runtime validation programme as started merely because those documents exist.
- A.4.2 still requires its own implementation and closure evidence (including the specific runtime/security tests listed in §4) before it can be frozen.
- After A.4.2 closure is reviewed and accepted, proceed with formal A.5 test execution using the prepared A.5 documents.

This preserves the explicit A.4.2 §17 gate while acknowledging the planning work already present in the repository.

**Recommended working rule:** Implement against the approved contract baseline, preserve all existing closure criteria, and keep A.4.2 formally open until its required implementation and evidence are complete.

## 2. Frozen architecture and contract inventory

The following counts and boundaries remain unchanged:

| Contract item | Frozen baseline |
|---|---:|
| OAuth database tables | 9 |
| Callable `private.oauth_*` database functions | 5 |
| Public API operations | 11 |
| Investigation stages | 9 |
| Event types | 38 |
| Persisted event-envelope fields | 14 |
| Published guide root properties | 18 |

The nine tables are:

1. `oauth_applications`
2. `oauth_investigations`
3. `oauth_investigation_runs`
4. `oauth_investigation_stage_runs`
5. `oauth_investigation_events`
6. `oauth_guide_sources`
7. `oauth_evidence_claims`
8. `oauth_test_runs`
9. `oauth_guide_versions`

The five callable functions are:

- `private.oauth_claim_next_run`
- `private.oauth_renew_run_lease`
- `private.oauth_append_event`
- `private.oauth_publish_guide`
- `private.oauth_respond_to_review`

The internal append-only trigger guard `private.guard_run_resume_requests_append()` is not a sixth callable runtime `oauth_*` function.

The nine stages remain:

1. `application_resolution`
2. `documentation_discovery`
3. `managed_oauth_lookup`
4. `evidence_extraction`
5. `test_planning`
6. `browser_execution`
7. `guide_composition`
8. `guide_validation`
9. `guide_publication`

### 2.1 Architecture boundaries

- WeWeb calls the FastAPI service; it does not connect directly to the database using privileged credentials.
- FastAPI and the Python worker are separate processes/services with separate database identities.
- Supabase PostgreSQL is the durable source of truth and queue/state store.
- Supabase Broadcast is a refresh signal only; it is not the authoritative event payload source.
- Railway is the intended hosting platform for the API and worker.
- Browser/WeWeb code must never receive database credentials, `service_role`, worker credentials, lease capabilities/digests, provider secrets or artifact resolver internals.
- The runtime roles remain `oauth_api`, `oauth_worker` and the NOLOGIN SECURITY DEFINER owner `oauth_function_owner`.

### 2.2 Lease, resume and retry invariants

- Lease duration remains 30–3600 seconds.
- The worker receives a one-time capability; the database stores only its SHA-256 digest in run metadata as `lease_capability_sha256`.
- Fencing checks run ID, worker ID, generation, expiry and capability digest. A stale worker must not write after a new claim rotates the generation/capability.
- Expiry recovery occurs through the existing worker claim path, not API 10 explicit resume.
- API 10 explicit resume is limited to the latest failed run with `last_error.retryable=true`, no unresolved review, valid compatibility and no active lease.
- Resume preserves the same run UUID/number and appends request history. Retry creates a new run UUID and increments the run number.
- Cross-run artifact reuse remains disabled. Same-run reuse is allowed only after deterministic compatibility and artifact-integrity checks.
- Fingerprints use canonical JSON + SHA-256 and include effective input/config/build/stage/dependency fingerprints. They exclude run IDs, attempts, sequence, trace, idempotency, lease, worker identity and nonsemantic timestamps.
- Latest-attempt rules remain authoritative. Never fall back to an older completed attempt when the latest attempt is incomplete.
- Reuse requires a descriptor, resolver, actual bytes hash, schema/type/status validation and explicit freshness policy. Missing, ambiguous, stale or unverifiable artifacts are not reused.
- Browser side effects remain classified as read-only, idempotent/retry-safe, cleanup-required or non-repeatable. Non-repeatable actions are not automatically retried.

### 2.3 Events and guide persistence

- The event taxonomy remains 38 types with an exact 14-field persisted envelope.
- Twenty nested event payload schemas remain without complete source-recovered definitions. Do not invent fields or tighten SQL validation based on guesses. Define and test those payloads against their actual producer implementations before enabling the corresponding paths.
- API 5 remains an explicit public allowlist projection; it must not expose raw payloads, metadata, error details, artifact references or idempotency internals.
- The generated guide is stored as the complete JSON value in `oauth_guide_versions.guide_json`.
- The guide retains exactly 18 root properties.
- API 8 returns the exact persisted JSON; it must not reconstruct, normalize or silently alter the stored guide.

## 3. Approved A.4.2 decision areas

The A.4.2 review draft records decisions 1–8 as approved on 2026-12-07:

1. API 1 URL/input/SSRF policy.
2. API 4 latest-run response.
3. API 5 public event redaction.
4. API 11 minimal health/version/exposure.
5. API 10 eligibility and deterministic compatibility/reuse.
6. Stable error registry and endpoint HTTP status matrix.
7. Rate limits/HTTP 429, exact CORS origins, request/query limits and timeouts.
8. Worker concurrency baseline, secrets provisioning/rotation, logging/retention baseline and public prototype restrictions.

These decisions are implementation inputs, not evidence that their controls already exist in a running service.

## 4. A.4.2 formal closure checklist

The following closure items remain open unless implementation evidence is added and reviewed. This checklist intentionally preserves the A.4.2 closure requirements.

| ID | Required implementation/validation | Closure evidence expected | Status |
|---|---|---|---|
| C1 | API 1 URL/input/SSRF implementation and adversarial runtime tests | Actual FastAPI path plus hostile URL, DNS, redirect and network-boundary tests | Open |
| C2 | Stable error-code and HTTP status mapping | Central error mapping exercised through actual HTTP routes, including exact response/status tests | Open |
| C3 | Event payload schema handling | Source-recovered producer contracts and tests; unresolved 20 schemas remain safely deferred, not invented | Partially specified; producer/runtime proof open |
| C4 | API 5 serializer/repository implementation and 32 redaction/leakage test groups | Actual serializer/repository plus response, logs, Broadcast and leakage tests | Open |
| C5 | API 11 health/version route, package metadata and Railway healthcheck configuration | Actual route, build/version metadata and verified Railway healthcheck | Open |
| C6 | API 10 deterministic compatibility/reuse implementation and runtime tests | Actual compatibility evaluator, resolver/bytes verification, latest-attempt and same-run resume tests | Open |
| C7 | Operational controls | Verified ingress/WAF rate limiting, CORS, request/query limits, timeouts, per-process worker concurrency, secrets provisioning/rotation, structured redacted logs/retention and synthetic-only UI warning | Open |
| C8 | Worker replica count and global queue saturation threshold | Defer until Railway resources and synthetic load evidence are inspected; suggested >100 queue threshold is not approved | Deferred decision |
| C9 | Railway log retention and telemetry destination | Verify actual platform capability and selected destination before claiming operational readiness | Deferred decision |
| C10 | SQL/contract cross-check | Existing read-only cross-check was against candidate migrations, not a live shared-Supabase inspection | Candidate migration review recorded; live inspection not performed |
| C11 | API 7 pagination boundary | Preserve documented limit/offset behaviour and nonnegative offset; no upper offset cap is approved | Contract constraint; preserve |

### 4.1 Additional explicit constraints

- Do not use Supabase `service_role` as a runtime shortcut.
- Keep API and worker database credentials separate.
- CORS origins documented in the A.4.2 draft are `https://oauth-agent-production.weweb.io` and `https://oauth-agent-editor.weweb.io`; confirm the actual WeWeb preview iframe Origin during browser testing before relying on the allowlist.
- The prototype remains synthetic/demo-only until authentication and per-user ownership are implemented. The UI must warn that investigation history and guides are public to the prototype audience.
- Do not claim that the current draft CORS values, timeouts, rate limits or logging rules are deployed until verified in the actual service/platform.
- Exact worker replica count, global queue threshold, actual Railway log retention and telemetry destination remain unapproved/unverified.
- API 7 uses limit/offset with nonnegative offset and no upper cap; do not add an unapproved cap.

## 5. Repository evidence versus missing runtime proof

The A.5.6 branch inspection found a repository containing documentation, migrations/rollbacks, SQL/Python/concurrency tests and a PostgreSQL 17 GitHub Actions workflow. It did not find a completed FastAPI entry point, separate worker process, Playwright orchestration runtime, Docker/Railway service configuration or full E2E implementation in that inspected branch.

The current workflow runs a disposable PostgreSQL 17.11 service, bootstraps a baseline, applies migrations 003–006, runs schema/security assertions, database smoke tests, database concurrency scripts, Python unittest discovery, rollback checks and baseline restoration. It uploads workflow artifacts with a configured 30-day retention.

The latest A.5.6 CI run recorded in the project handoff was Run #92 and passed all 25 workflow steps. That is positive evidence for the database/migration/test checks in that workflow only. It is not evidence of actual FastAPI HTTP behaviour, real worker processes, Playwright isolation, provider integration, artifact byte verification, Railway deployment or end-to-end guide generation.

### 5.1 Existing test assets

- `tests/sql/bootstrap.sql`
- `tests/sql/assert_migration.sql`
- `tests/sql/assert_rollback.sql`
- `tests/sql/api1_application_identity_smoke.sql`
- `tests/sql/api10_resume_smoke.sql`
- `tests/sql/api2_3_investigation_read_smoke.sql`
- `tests/sql/api6_8_guide_read_smoke.sql`
- `tests/sql/runtime_smoke.sql`
- `tests/concurrency/worker_claim_race.sh`
- `tests/concurrency/api10_resume_race.sh`
- `tests/test_review_request_canonicalization.py`

Existing concurrency scripts exercise database-level contention; they do not prove concurrent HTTP requests through FastAPI or multiple complete worker application processes. Some existing scripts use fixed sleep/pg_sleep timing. A.5.4's deterministic-barrier requirements remain applicable.

### 5.2 External platform state not inspected

This reconciliation does not assert the state of:
- Any shared Supabase project or its live schema/data.
- OAuth Assignment Railway services, environment variables, healthchecks or logs.
- Composio managed OAuth app settings or provider credentials.
- WeWeb production/preview configuration or the actual preview iframe Origin.

The connected Railway account inspection previously found only an unrelated `notes-agents` project; that project is not part of this assignment and must not be altered or repurposed.

## 6. Consolidated implementation roadmap

The A.5.1–A.5.6 documents remain useful detailed references. Consolidate execution and sequencing, not the underlying contracts or test coverage.

| Consolidated workstream | Includes | Main output | Entry condition |
|---|---|---|---|
| 1. Contract baseline reconciliation | A.4.2 decisions and closure checklist | One authoritative map of approved decisions, open gates and deferrals | This document reviewed |
| 2. Runtime foundation | FastAPI app, separate worker process, dependency/configuration setup, startup/shutdown, logging, DB connectivity, API 11 health/version, role boundaries | Runnable API and worker skeleton with disposable DB integration | Contract baseline accepted; no schema change needed |
| 3. Core API and investigation pipeline | 11 API operations and nine existing stages, implemented incrementally | First vertical slice, then complete stage orchestration | Runtime foundation passes smoke tests |
| 4. Consolidated security and integration validation | A.5.1 + A.5.2 + A.5.3 + A.5.4 + A.5.5 | Executable API/DB/worker/recovery/concurrency/SSRF/browser/artifact/redaction/E2E validation | Relevant implementation paths exist |
| 5. Deployment and release readiness | A.5.6 plus platform-specific operational decisions | Staging evidence, measured capacity, telemetry/retention verification and release decision package | Lower-level gates pass; deployment separately authorized |

### 6.1 Mapping the A.5 documents

- **A.5.1 + A.5.2:** retain as detailed testing architecture/environment-isolation references; execute as part of consolidated security/integration validation.
- **A.5.3:** retain fixture definitions and the 11-operation API matrix; execute with actual API and synthetic fixtures.
- **A.5.4:** use database/worker/recovery checks both during runtime foundation and consolidated validation.
- **A.5.5:** execute security, browser egress, artifact integrity, provenance and leakage checks when those actual runtime paths exist.
- **A.5.6:** use its E2E journey catalogue, CI schedule, evidence rules and G0–G7 release gates in deployment/release readiness.

Do not delete or supersede detailed A.5 documents merely to make the roadmap shorter.

### 6.2 Recommended first implementation slice

After this reconciliation is reviewed, the smallest useful implementation slice is:

1. Establish the Python project structure and locked dependencies.
2. Implement configuration validation without embedding secrets in source.
3. Implement the FastAPI application factory and API 11 health/version endpoint.
4. Implement the separate worker entry point and safe startup/shutdown skeleton.
5. Establish distinct API/worker database connection identities/configuration.
6. Add structured, redacted logging and the approved error-envelope foundation.
7. Run both processes against a disposable PostgreSQL 17 environment.
8. Add tests proving health/version, configuration failure, role separation and clean shutdown.

This slice must not add a table, column, callable database function, endpoint beyond the already approved API 11, event type, stage, event-envelope field, guide root property or new architecture component. It does not require shared Supabase writes or Railway deployment.

## 7. Consolidated validation and release evidence

Use the A.5.6 release gates as the top-level evidence index:

| Gate | Evidence domain | Required proof |
|---|---|---|
| G0 | Contract/architecture integrity | Frozen counts, approved contracts and no undocumented drift |
| G1 | Database/privilege integrity | PostgreSQL 17 migrations, RLS/grants, transactionality, immutability and rollback |
| G2 | API contracts/data exposure | All 11 HTTP operations, exact response/status/error and redaction tests |
| G3 | Worker lifecycle/recovery | Actual worker process, nine stages, lease fencing, concurrency and recovery |
| G4 | Security/browser/artifact | SSRF/DNS/egress, Playwright isolation, artifact bytes/hash/provenance and leakage |
| G5 | End-to-end journeys | Actual API-to-worker-to-guide journeys with persisted-state and public-response assertions |
| G6 | Staging/operations | Separately verified API/worker deployment, health, identities, secrets, telemetry and measured capacity |
| G7 | Release authorization | Reviewed G0–G6 evidence, no unresolved P0, documented risks and explicit authorization |

A passing database test must not be presented as a passing API test. A mocked browser test must not be presented as proof of actual network egress isolation. A plan or skipped test is not a pass. Use PASS, FAIL, BLOCKED or DEFERRED with evidence and a reason; do not convert missing evidence into success.

P0 security, secret-leakage, stale-worker, artifact-integrity and guide-publication safety defects block the affected capability. They cannot be treated as ordinary schedule deferrals. P1 risks require explicit acceptance with scope, mitigation, owner and review date. P2 items may be scheduled after required safety and lifecycle gates pass.

## 8. Safe deferrals and decisions requiring separate approval

The following remain deferred or unapproved until supported by platform inspection, producer evidence or a separate decision:

- Exact worker replica count.
- Global queue saturation threshold (including the suggested >100 threshold).
- Throughput/latency SLOs and load targets.
- Actual Railway log-retention capability and telemetry destination.
- Actual WeWeb preview iframe Origin.
- Complete nested payload schemas for the 20 unresolved event types.
- Any new artifact storage service, public download route or universal artifact-size/malware-scanning policy.
- Production OAuth/provider credential and live-account testing strategy.

If implementation appears to require a new database object, grant, endpoint, event type, stage, event-envelope field, guide root property, service or architecture change, stop and request a separate review. Do not make the change implicitly as part of implementation.

## 9. Restrictions and change control

This reconciliation authorizes documentation review and implementation planning only. It does not authorize:

- Changing the frozen schema or migrations.
- Adding API operations, event types, stages, envelope fields or guide root properties.
- Changing approved API request/response/status/error contracts.
- Changing the approved lease, review, resume/retry, artifact-reuse or publication semantics.
- Using the unrelated Railway `notes-agents` project.
- Accessing or changing shared Supabase state.
- Provisioning, displaying, rotating or storing credentials.
- Deploying API/worker services or changing platform configuration.
- Merging any PR or enabling production use.

Any such action requires a separate explicit approval and, where relevant, a read-only impact review first.

## 10. Review checklist and next handoff

- [ ] Confirm the distinction between approved contract baseline and formally open A.4.2 closure.
- [ ] Confirm frozen architecture counts and security invariants.
- [ ] Confirm all C1–C11 closure items and deferrals remain accurate.
- [ ] Confirm the current CI evidence is described only as database/migration validation.
- [ ] Confirm A.5.1–A.5.6 remain detailed references and the roadmap consolidates execution only.
- [ ] Confirm the first implementation slice does not require schema or architecture changes.
- [ ] Confirm no shared service, credential, deployment or merge action is implied.

**Recommended next step after review:** begin the Runtime Foundation workstream with a repository-only design/implementation plan, then seek approval before code changes. Keep A.4.2 formally open until its implementation and validation closure checklist is satisfied.
