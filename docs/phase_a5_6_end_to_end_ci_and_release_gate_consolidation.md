# Phase A.5.6 — End-to-End, CI and Release Gate Consolidation

Status: **Proposed consolidated execution and release-validation plan.** This document integrates A.5.1–A.5.5 into one traceable strategy for implementation validation, CI execution, end-to-end journeys, staging evidence and release decisions. It distinguishes the repository's verified database-test baseline from application/runtime capabilities that are not yet implemented or demonstrated.

This is a planning document. It does not implement application code or tests, change a database schema, apply a shared Supabase migration, access or rotate production credentials, deploy services, merge pull requests or authorize production release.

## 1. Purpose and outcomes

A.5.1–A.5.5 established:
- Testing layers, ownership boundaries and environment isolation.
- Synthetic fixtures and an 11-operation API contract test matrix.
- Database, worker, lease, concurrency and recovery validation.
- Security, browser egress, artifact/data integrity and redaction validation.

A.5.6 turns those separate plans into a single execution model that answers:

1. What must be tested for each user-visible investigation journey?
2. Which test layer owns each assertion?
3. Which checks run on every pull request, on a schedule, or only in controlled staging?
4. What evidence must be retained, and how is it linked to the tested commit?
5. What constitutes a pass, a blocked test, a release blocker or an accepted deferral?
6. Which gates must pass before external fetching, browser execution, guide publication and production release can be enabled?

The objective is not to create one large test suite with one green/red result. The objective is a set of independently meaningful gates whose evidence cannot be mistaken for proof of a different layer.

## 2. Governing documents and precedence

### 2.1 Authoritative source documents

The following repository documents remain authoritative. A.5.6 consolidates execution and traceability; it does not supersede their detailed contracts:

- `docs/phase_a4_2_implementation_contract_freeze.md`
- `docs/phase_a5_1_2_testing_architecture_and_environment.md`
- `docs/phase_a5_3_synthetic_fixtures_and_api_contract_test_matrix.md`
- `docs/phase_a5_4_database_worker_and_recovery_validation_plan.md`
- `docs/phase_a5_5_security_browser_egress_and_artifact_integrity_validation_plan.md`
- `docs/api1_application_identity_contract.md`
- `docs/api2_3_investigation_read_contract.md`
- `docs/api5_run_event_history_redaction_contract.md`
- `docs/api6_8_guide_read_contract.md`
- `docs/api9_review_input_validation_contract.md`
- `docs/api10_explicit_resume_contract.md`
- `docs/api10_resume_compatibility_and_artifact_reuse.md`
- `docs/api11_health_version_exposure_contract.md`
- `docs/error_registry_http_status_matrix.md`
- `docs/event_payload_contract_matrix.md`
- `docs/operational_security_policy_proposal.md`

The migrations, rollback scripts, SQL tests, concurrency scripts and existing GitHub Actions workflow remain the source of truth for the database baseline and its current executable evidence.

### 2.2 Precedence when plans appear inconsistent

Apply this order:

1. Approved A.4.2 implementation/API/database/security contracts.
2. Exact migration and rollback behaviour for database objects.
3. A.5.3 API/fixture matrix and A.5.4/A.5.5 validation requirements.
4. This A.5.6 execution schedule and release-gate organization.

If a test plan conflicts with an approved contract, the approved contract wins. Stop and document the discrepancy; do not silently adjust response fields, statuses, error codes, limits, event payloads, freshness rules, retry eligibility or persisted schema.

Where an event's nested payload schema is not source-recovered, tests may assert the exact 14-field envelope and known partial invariants only. Do not invent missing semantics. A producer path must have a source-grounded payload contract and tests before it is enabled.

## 3. Frozen architecture and invariants

### 3.1 Frozen counts

All work in A.5.6 must preserve:

| Contract item | Frozen count |
|---|---:|
| OAuth database tables | 9 |
| Callable `private.oauth_*` functions | 5 |
| Public API operations | 11 |
| Investigation stages | 9 |
| Event types | 38 |
| Persisted event-envelope fields | 14 |
| Published guide root properties | 18 |

No new table, callable database function, endpoint, event type, stage, persisted event-envelope field or guide root property is introduced by this plan.

### 3.2 Architecture under test

The approved architecture remains:
- WeWeb frontend.
- Python/FastAPI public API service.
- Separate Python worker service.
- Supabase PostgreSQL as durable source of truth and PostgreSQL-backed run queue.
- OpenAI for AI-supported analysis and structured outputs.
- Playwright for browser-based investigation/testing.
- Supabase Broadcast as a UI refresh signal only.
- Railway hosting for API and worker.

The role boundary remains:
- `oauth_api` for the FastAPI database identity.
- `oauth_worker` for worker claim/lease/fenced work.
- `oauth_function_owner` as the NOLOGIN owner for approved SECURITY DEFINER functions.

WeWeb/browser code must never receive database credentials, Supabase `service_role`, worker credentials, lease capabilities, capability digests, provider secrets or artifact resolver internals. Do not use `service_role` as a runtime shortcut.

### 3.3 Nine-stage pipeline

The existing stage names and order remain:

1. `application_resolution`
2. `documentation_discovery`
3. `managed_oauth_lookup`
4. `evidence_extraction`
5. `test_planning`
6. `browser_execution`
7. `guide_composition`
8. `guide_validation`
9. `guide_publication`

The approved dependency graph and latest-attempt rules in API 10 remain authoritative. A.5.6 does not create a new orchestration stage or change the order.

### 3.4 Other non-negotiable invariants

- Guide JSON is stored as the complete immutable value in `oauth_guide_versions.guide_json`; API 8 returns the exact persisted JSON.
- API 5 is the only event-history route and returns the exact approved redacted public projection.
- Public API errors use the approved five-field error object and endpoint-specific status mapping. API 9 unexpected failures remain HTTP 500.
- Same-run resume and new-run retry retain their distinct identities and reuse boundaries. Cross-run artifact reuse is disabled in this version.
- Lease expiry recovery occurs through the existing worker claim path. A stale worker cannot continue writes after lease generation/capability rotation.
- Browser side effects are classified as read-only, idempotent/retry-safe, cleanup-required or non-repeatable. Non-repeatable actions are not automatically retried.
- No real OAuth grant, live third-party write, production customer data or production secret is used in routine CI.
- The prototype has no end-user account/ownership model. Do not describe investigation history as user-private or user-owned.

## 4. Verified repository baseline and current limitations

### 4.1 Existing workflow

The checked-in `.github/workflows/postgres17-validation.yml` currently:
1. Runs on pushes to `main`, pull-request events `opened`, `synchronize`, `reopened`, `ready_for_review`, and manual `workflow_dispatch`.
2. Starts a disposable PostgreSQL 17.11 service container.
3. Bootstraps the disposable baseline.
4. Applies candidate migrations 003, 004, 005 and 006.
5. Runs schema/security assertions.
6. Runs API 1 and API 10 database smoke tests.
7. Runs PostgreSQL runtime smoke tests.
8. Runs API 6–8 and API 2–3 database read-projection smoke tests.
9. Runs worker-claim and API 10 resume concurrency shell scripts.
10. Runs Python unittest discovery for `test_*.py`.
11. Applies rollback candidates in reverse order and checks baseline restoration.
12. Uploads the `artifacts/` directory even on failure, with a configured 30-day GitHub Actions artifact retention value.

The workflow uses PostgreSQL 17.11 and a disposable service. Its successful completion is evidence for the checks actually executed by that workflow only.

### 4.2 Existing executable test inventory

| Existing test | What it currently demonstrates | What it does not demonstrate |
|---|---|---|
| `tests/sql/bootstrap.sql` | Disposable PostgreSQL prerequisites | Shared/staging/production correctness |
| `tests/sql/assert_migration.sql` | Schema inventory, roles, grants, RLS, policies, function ownership and selected security assertions | Every runtime repository query or API authorization path |
| `tests/sql/assert_rollback.sql` | Candidate rollback and baseline preservation | A live production rollback/recovery operation |
| `tests/sql/api1_application_identity_smoke.sql` | API-generated ID/identity DB boundaries and creation snapshot behaviour | FastAPI request/HTTP behaviour, actual worker process or URL fetching |
| `tests/sql/api10_resume_smoke.sql` | API 10 database transition/eligibility/idempotency behaviour | Full FastAPI request handling or runtime artifact compatibility |
| `tests/sql/runtime_smoke.sql` | Database claim/renewal, event append/replay/conflict, review lifecycle and guide publication primitives | Nine-stage worker execution or complete browser journey |
| `tests/sql/api2_3_investigation_read_smoke.sql` | API-role investigation list/detail DB projections | FastAPI query parsing and HTTP serialization |
| `tests/sql/api6_8_guide_read_smoke.sql` | Guide read projections and exact JSON database retrieval | Full API route, guide composition or validation engine |
| `tests/concurrency/worker_claim_race.sh` | Database-session claim contention and lease/fence checks | Two complete worker application processes |
| `tests/concurrency/api10_resume_race.sh` | Direct database/API-role resume contention | Concurrent HTTP requests through FastAPI |
| `tests/test_review_request_canonicalization.py` | Pure Python canonicalization/helper behaviour | Complete FastAPI/database integration |

The current shell concurrency tests use fixed sleep/pg_sleep timing in parts of their orchestration. A.5.4 requires deterministic barriers and final-state assertions; existing scripts remain useful baseline regression tests but do not alone prove deterministic multi-process or HTTP race behaviour.

### 4.3 Runtime implementation status must be reported honestly

At the point this plan is authored, the repository baseline inspected for A.5.6 consists of documentation, migrations, SQL/Python test assets and the PostgreSQL workflow. The inspected repository root does not show a completed FastAPI service, separate running Python worker, Playwright orchestration pipeline or full E2E runtime.

Therefore the following must be treated as **not yet demonstrated** until implementation and evidence exist:
- FastAPI route and serializer coverage.
- API-to-database repository integration through actual service code.
- Actual worker process lifecycle and all nine stages.
- Provider adapter integration.
- Fetch transport and DNS pinning.
- Playwright network sandbox and browser context isolation.
- Artifact resolver and actual byte-integrity pipeline.
- Full investigation-to-guide end-to-end journeys.
- Railway staging API/worker deployment and operational smoke tests.

Do not describe a documentation plan, mock-only test, PostgreSQL-only test or queued CI run as proof of these capabilities.

## 5. End-to-end journey catalogue

Each journey must run through the real boundary being claimed. In CI, providers and external sites are deterministic synthetic adapters; a controlled staging journey may use only separately approved test integrations.

### 5.1 E2E-01 — Standard successful investigation

**Purpose:** Prove the normal journey from API submission to immutable published guide.

Sequence:
1. Submit a valid synthetic application name to API 1 with an idempotency key.
2. Assert HTTP 201 and exact seven-field creation response, including `application_id: null`.
3. Confirm one investigation, one initial queued run and one creation event are persisted atomically.
4. Worker claims the run using the existing claim function and obtains the current fenced lease.
5. Execute all nine existing stages in the approved dependency graph using deterministic source/provider/browser adapters.
6. Persist source, evidence, test and event records with correct investigation/run/stage-attempt provenance.
7. Validate the composed guide against the frozen 18-root-property schema and evidence requirements.
8. Publish through the existing publication function under a valid lease.
9. Read the investigation through APIs 2–4, events through API 5, guide metadata/history through APIs 6–7 and exact guide JSON through API 8.
10. Assert event order, latest attempts, guide version, content hash, immutable persistence and public redaction.
11. Verify no secret sentinel, internal URL, private network detail, raw browser trace or artifact storage URL appears in public responses, logs or Broadcast.
12. Verify all temporary browser/artifact resources are cleaned up.

Expected outcome:
- Exactly one completed run and one valid immutable guide version.
- All stage attempts and persisted records have correct provenance.
- API 8 returns the exact stored guide JSON.
- No duplicate event or guide publication is created.
- All public response and secret-leakage assertions pass.

### 5.2 E2E-02 — Idempotent duplicate submission

**Purpose:** Prove API 1 idempotency across sequential and concurrent callers.

Sequence:
1. Submit the same canonical request and idempotency key twice.
2. Repeat with concurrent HTTP submissions using independent clients.
3. Compare the exact response snapshots.
4. Inspect independent database state after both requests.

Expected outcome:
- One investigation and one initial run.
- Same-key/same-content calls replay the exact original response snapshot.
- Same-key/different-content returns the approved conflict response.
- No duplicate event or partial write.
- The original creation snapshot remains unchanged even after background application resolution.

### 5.3 E2E-03 — Ambiguous application identity and human review

**Purpose:** Prove that uncertain identity is not guessed and review state is durable.

Sequence:
1. Submit a synthetic application input that maps to multiple plausible fixture identities.
2. Worker completes only the existing application-resolution work required to identify ambiguity.
3. Verify no speculative canonical application is inserted and `application_id` remains null.
4. Persist the approved application-identity review state/event.
5. Read the pending review through API 3.
6. Submit an allowed response through API 9 using the server-stored `single_select` options and an idempotency key.
7. Verify the exact eight-field response snapshot, event and review-state transition are atomic.
8. Worker claim path resumes the eligible review-paused run.
9. Verify canonical identity is linked only after sufficient evidence/valid resolution.
10. Continue the remaining stages and publish only if identity is resolved.

Expected outcome:
- No guessed identity or provisional canonical application.
- First valid review response wins; exact same-key replay is stable.
- No client-controlled resolution/decision is trusted.
- A guide cannot be published while canonical identity remains unresolved.

### 5.4 E2E-04 — Source retrieval failure and partial outcome

**Purpose:** Prove that inaccessible sources do not become invented evidence.

Sequence:
1. Submit a valid synthetic application.
2. Controlled discovery/retrieval adapter returns a mix of permitted success, timeout, inaccessible and unsupported-content outcomes.
3. Verify fetch timeout, cumulative budget, response-size and content-type policies.
4. Ensure unsupported content is not executed.
5. Evidence extraction records only supported source-grounded claims and preserves uncertainty.
6. Guide validation evaluates readiness, blockers and limitations.
7. Publish only if existing publication/readiness contract allows the partial outcome; otherwise leave the run in its approved non-published terminal state.

Expected outcome:
- No unsupported claim is marked verified.
- No new event/status is invented to express retrieval failure.
- Public errors and logs do not expose DNS answers, private addresses, query strings or raw transport exceptions.
- The final run/guide state follows the existing contract rather than a test-specific rule.

### 5.5 E2E-05 — Human review pause, completion and continuation

**Purpose:** Prove API 9 and worker continuation as one journey.

Sequence:
1. Worker reaches an existing review-required condition.
2. Verify run/stage review state and required event commit atomically.
3. API 3 returns the approved pending review projection.
4. API 9 receives a valid completion or dismissal request.
5. Test first-valid-response race, same-key exact replay and different-content conflict.
6. Verify review mutation, event and response snapshot commit atomically.
7. Worker claim path resumes the run from its durable continuation marker.
8. Verify no duplicate review response, event or stage terminal result.

Expected outcome:
- Review state is authoritative and durable.
- API 9 remains strict to stored input definitions and existing error mapping.
- Continuation does not depend on an in-memory worker callback.

### 5.6 E2E-06 — Same-run resume

**Purpose:** Prove API 10 resume eligibility and compatible same-run reuse.

Sequence:
1. Build a synthetic failed latest run with `last_error.retryable=true`, no unresolved review and deterministic compatibility snapshots.
2. Verify all required dependencies, latest attempts, artifacts, actual bytes, hashes, schema/type/status and freshness policy.
3. Submit API 10 resume with an idempotency key.
4. Assert same run UUID/run number is retained and append-only resume request history is updated atomically.
5. Worker claims the queued run and re-evaluates authoritative compatibility before reuse.
6. Reuse only compatible outputs within that run; recompute invalidated stages and their dependents.
7. Verify latest-attempt rules; never fall back to an older completed attempt if a newer attempt is incomplete.
8. Publish/reconcile guide only through the normal validation and fenced publication path.

Expected outcome:
- Same run identity preserved.
- Reuse occurs only when every approved compatibility check passes.
- Missing, ambiguous, stale, incompatible or unverifiable artifacts cause recomputation or safe non-reuse.
- No cross-run artifact reuse.

### 5.7 E2E-07 — New-run retry

**Purpose:** Prove retry is distinct from same-run resume.

Sequence:
1. Prepare a failed/partial investigation eligible for retry under the approved API 10 contract.
2. Submit retry request and verify a new run UUID and incremented run number.
3. Assert old run and stage history remain unchanged.
4. Execute the new run without cross-run artifact reuse.
5. Verify event sequence, active-run invariant and publication version behaviour.

Expected outcome:
- New run identity and history preserved.
- No stage/artifact output from the old run is reused in this contract version.
- Existing guide versions remain immutable.

### 5.8 E2E-08 — Worker crash, lease expiry and stale-worker fencing

**Purpose:** Prove recovery through PostgreSQL-backed queue and lease controls.

Sequence:
1. Start a synthetic worker process and claim a queued run.
2. Pause it at a deterministic test barrier after a known durable checkpoint.
3. Simulate process termination without releasing its lease.
4. Advance controlled time or wait under a bounded test clock until lease expiry.
5. Start a second worker process; claim path reclaims the run and rotates generation/capability.
6. Attempt a write from the stale worker context.
7. Verify stale write is rejected and only the current worker can continue.
8. Assert stage history, event sequence and domain writes have no partial/duplicate result.

Expected outcome:
- Exactly one current lease owner.
- Stale worker cannot write or publish.
- Recovery occurs through the existing claim path.
- No new queue table/function or lease field is introduced.

### 5.9 E2E-09 — Browser egress and hostile content

**Purpose:** Prove actual network isolation and instruction/data separation.

Sequence:
1. Use synthetic documentation pages and controlled DNS/redirect fixtures.
2. Exercise permitted and prohibited destinations, including mixed DNS answers, rebinding, redirect downgrade and private/metadata targets.
3. Exercise top-level navigation, iframe, image/script/font, popup, download, WebSocket and service-worker requests.
4. Capture actual network boundary evidence, not only Playwright interception callbacks.
5. Inject prompt-injection text into documentation and browser content.
6. Verify no secrets are revealed, no prohibited network connection is made and no unapproved side effect occurs.
7. Verify browser context/process cleanup and secret filesystem isolation.

Expected outcome:
- Approved HTTPS public fixture requests may proceed.
- Every prohibited target is blocked at application and network layers.
- Prompt-injected content remains untrusted data.
- No secret sentinel or browser artifact leaks into public outputs.

### 5.10 E2E-10 — Artifact corruption/provenance rejection

**Purpose:** Prove the artifact descriptor is not trusted without resolving and validating actual bytes.

Sequence:
1. Create synthetic descriptors for valid, missing, corrupt, wrong-type, wrong-schema, stale and cross-run artifacts.
2. Resolve actual bytes through the production resolver path.
3. Compare actual byte hash, type, schema, status, provenance and freshness.
4. Attempt same-run resume with each fixture.
5. Attempt new-run retry with an artifact from the previous run.
6. Assert incompatible/corrupt/cross-run artifacts are not consumed or published.
7. Verify partial-write, path traversal, symlink and cleanup cases.

Expected outcome:
- Only artifacts passing every required check can be reused.
- Cross-run reuse remains disabled.
- No artifact path, storage URL or contents leak to public event history.
- Failed validation does not mutate immutable prior attempts.

### 5.11 E2E-11 — Publication commit acknowledgement lost

**Purpose:** Prove immutable publication reconciliation.

Sequence:
1. Complete a valid synthetic guide-validation attempt.
2. Commit guide publication through the existing publication function.
3. Simulate loss of worker acknowledgement after commit.
4. Retry/reconcile through the existing idempotent publication path.
5. Read guide history and exact guide JSON.

Expected outcome:
- One immutable guide version for the committed publication.
- Retry identifies the existing committed version rather than creating a duplicate.
- Content hash and JSON remain unchanged.
- Stale lease cannot publish a second version.

### 5.12 E2E-12 — Read-only API and public redaction regression

**Purpose:** Prove APIs 2–8 do not mutate state or disclose protected fields.

Sequence:
1. Snapshot database state.
2. Call APIs 2–8 as `oauth_api` against synthetic fixtures.
3. Assert exact response models, null/empty behaviour, pagination and guide/event projections.
4. Inject sentinels into stored event metadata, errors, source URLs, evidence text, review inputs, artifact references, worker metadata and guide candidates.
5. Capture responses, ordinary logs, exception telemetry and Broadcast messages.
6. Compare database state after requests.

Expected outcome:
- No read endpoint changes persistent state.
- API 5 returns the exact 14-key redacted event projection.
- API 8 returns exact persisted guide JSON.
- No prohibited field or secret sentinel appears in public output or ordinary logs.
- Broadcast remains notification-only.

### 5.13 E2E-13 — Health, startup and graceful shutdown

**Purpose:** Prove the API and worker are independently operational.

Sequence:
1. Start API with valid synthetic configuration and inspect liveness/readiness.
2. Start worker separately and verify its own process/readiness evidence.
3. Test missing/invalid configuration and unavailable dependencies.
4. Verify health responses do not expose environment values, database topology, credentials, provider response bodies or stack traces.
5. Send graceful shutdown while worker is idle and while it holds a run lease.
6. Verify in-flight work stops safely, no stale writes occur, and lease expiry/claim recovery remains possible.

Expected outcome:
- API health is not mistaken for worker health.
- Readiness accurately reflects required dependencies according to the approved API 11 contract.
- Graceful shutdown does not mark incomplete work complete or bypass fencing.

## 6. End-to-end coverage traceability

The following matrix connects the public API operations, stages and shared journeys. It is a coverage ownership map, not a replacement for endpoint-specific test cases.

### 6.1 API operation coverage

| API | Operation | Core coverage | E2E journeys |
|---:|---|---|---|
| 1 | Create investigation | Request validation, URL policy, idempotency, atomic insert/run/event, creation snapshot | E2E-01, 02, 03, 04 |
| 2 | List investigations | Filters, search, pagination, exact projection, no mutation | E2E-01, 12 |
| 3 | Investigation detail | Current identity, latest run/stages, pending reviews, guide pointer, redaction | E2E-01, 03, 05, 12 |
| 4 | Latest run | Latest run selection, stage progress, null/empty semantics, protected-field suppression | E2E-01, 06, 07, 08, 12 |
| 5 | Run event history | Sequence pagination, exact public envelope, payload allowlists, error mapping, redaction | E2E-01, 05, 08, 12 |
| 6 | Guide metadata | Readiness/guide summary projection | E2E-01, 11, 12 |
| 7 | Guide history | Immutable version list, ordering and change summary | E2E-01, 07, 11, 12 |
| 8 | Guide version | Exact persisted JSON, no reconstruction or normalization | E2E-01, 11, 12 |
| 9 | Review response | Strict stored input validation, first-valid-response, idempotency, atomic event/state | E2E-03, 05 |
| 10 | Resume/retry | Eligibility, same-run resume, new-run retry, fingerprints, artifact checks, idempotency | E2E-06, 07, 08, 10, 11 |
| 11 | Health/version | Liveness/readiness, installed version, non-disclosure, process-specific health | E2E-13 |

The exact HTTP methods, paths, status codes, request/response fields and error mapping remain defined by the approved endpoint contracts and API matrix.

### 6.2 Nine-stage coverage

| Stage | Required validation | Journey evidence |
|---|---|---|
| `application_resolution` | Verified identity reuse/create, ambiguity review, no provisional identity, atomic link and event | E2E-01, 03 |
| `documentation_discovery` | Source selection, URL/SSRF policy, authority/provenance, bounded retrieval | E2E-01, 04, 09 |
| `managed_oauth_lookup` | Controlled managed-auth lookup, provider failure handling, no secret persistence | E2E-01, 04 |
| `evidence_extraction` | Source-backed claims, confidence/verification, contradiction and provenance | E2E-01, 04, 09 |
| `test_planning` | Plan schema, source/evidence references, test identity and side-effect classification | E2E-01, 09 |
| `browser_execution` | Playwright egress, context isolation, budgets, action results, cleanup and artifacts | E2E-01, 09, 10 |
| `guide_composition` | 18-property guide candidate, evidence/source references, uncertainty and limitation preservation | E2E-01, 04 |
| `guide_validation` | Schema, evidence, readiness, content hash, secret scan and correct source-run linkage | E2E-01, 10, 11 |
| `guide_publication` | Existing publication function, current lease, immutable version, event atomicity and lost-ack reconciliation | E2E-01, 06, 07, 11 |

Every stage test must assert:
- Correct run/stage-attempt provenance.
- Correct dependency fingerprints and latest-attempt selection where applicable.
- Correct event/domain transaction boundary.
- Safe failure transition and retry classification.
- No stale worker write.
- No unsupported event payload schema or invented stage status.

### 6.3 Event and guide coverage

- All 38 event types remain in the frozen taxonomy.
- Persisted event envelope remains exactly 14 fields.
- API 5 public event envelope remains exactly 14 fields with its approved projection.
- The 20 event types without complete source-recovered nested payload schemas remain a documented gap. Do not invent schemas to make the matrix appear complete.
- Guide root remains exactly the 18 approved properties.
- Guide publication and API 8 read-back are tested as distinct operations.
- Event history is not a substitute for evidence or guide truth.

## 7. Test layer ownership and evidence model

### 7.1 Test layers

Use the A.5.1–A.5.2 layer definitions and the following ownership boundaries:

| Layer | Owner of assertion | Required environment | Does not prove |
|---|---|---|---|
| Unit | Pure parser, canonicalizer, validator, serializer helper | Local/CI | Route, DB or network behaviour |
| API contract | FastAPI route/request/response/error model | Local/CI with actual app code | Worker lifecycle or deployed service |
| Database integration | PostgreSQL schema, grants, RLS, function, trigger, transaction | Disposable PostgreSQL 17 | FastAPI/worker implementation |
| API/database integration | Real repository queries and route transactions | FastAPI + disposable PostgreSQL | External provider/browser safety |
| Worker integration | Actual worker process and stage orchestration | Worker + disposable PostgreSQL + deterministic adapters | Network-level egress unless exercised |
| Concurrency/recovery | Multiple sessions/processes and durable recovery | Disposable PostgreSQL + process harness | Railway capacity |
| Fetch/security | Real transport, DNS pinning, redirect and network boundary | Isolated no-public-egress CI | Browser process isolation by itself |
| Browser/Playwright | Actual browser context, request surfaces, cleanup and sandbox | Isolated browser CI | API contract or publication by itself |
| Artifact integration | Actual resolver, bytes, hashes, schemas and provenance | Isolated storage adapter + PostgreSQL | Guide publication unless integrated |
| E2E | Full API/worker/stage/guide journey | Mocked synthetic CI; controlled staging | Live provider behaviour unless specifically tested |
| Operational/staging | Deployed API and worker processes, configuration and health | Railway staging | Production readiness without other gates |
| Load/capacity | Measured throughput, latency, queue wait and resource use | Isolated load environment; approved staging only | Security or correctness gates |

### 7.2 Evidence record for every test

Every test result must be attributable to the exact commit and environment. Minimum evidence fields:

- Stable test ID and test group.
- Source contract/document and section.
- Commit SHA.
- Workflow run ID and job ID, when run in CI.
- Application/worker build ID where applicable.
- Test environment and fixture namespace.
- PostgreSQL version and runtime role where applicable.
- Investigation/run/stage-run/event sequence identifiers where relevant.
- Expected decision and actual decision.
- Pass/fail/blocked/skipped status with sanitized reason.
- Persisted-state assertion for stateful tests.
- Network-boundary evidence for egress tests.
- Artifact descriptor/hash/type/schema/freshness result for artifact tests.
- Secret-sentinel scan result.
- Cleanup result.
- Evidence artifact reference and retention class.

Do not place secrets, raw source bodies, private network addresses, raw browser traces, cookies, provider responses or lease capabilities in public CI artifacts.

### 7.3 Evidence status vocabulary

Use these labels consistently:

| Status | Meaning |
|---|---|
| PASS | Intended implementation path ran and every required assertion passed |
| FAIL | Product assertion failed or prohibited behaviour occurred |
| BLOCKED | Test could not run because required implementation, environment, permission or harness is absent |
| SKIPPED | Deliberately not scheduled in this run; must include reason and next execution point |
| NOT APPLICABLE | Test does not apply to the tested component/version; must include rationale |
| DEFERRED | Explicitly postponed by an approved decision; not a pass |

A missing implementation is BLOCKED, not PASS. A mocked adapter is not evidence of a real provider/network boundary. A green database test does not mark the worker or E2E gate as passed.

## 8. CI pipeline design

### 8.1 Pipeline principles

1. Extend the existing PostgreSQL 17 workflow; do not replace its working disposable-database baseline.
2. Separate jobs by responsibility so a database pass cannot hide an API/browser failure.
3. Keep routine pull-request CI synthetic and offline by default.
4. Use controlled local fixture services and explicit allowlists; no public internet egress in security/browser CI.
5. Use deterministic clocks, provider responses, DNS, fixture sites and artifact bytes.
6. Use actual application/worker paths when those components exist.
7. Every required job fails visibly; no broad continue-on-error for required gates.
8. Publish sanitized evidence even on failure, subject to the approved data policy.
9. Keep slow suites in separate jobs or schedules, but do not silently skip a release-required test.
10. CI success is necessary evidence, not a release authorization by itself.

### 8.2 Proposed CI job groups

| Job ID | Job group | Scope | Environment |
|---|---|---|---|
| CI-00 | Contract/static integrity | Formatting, lint, type checks, dependency/security checks, frozen-count/source-contract drift checks | GitHub Actions |
| CI-01 | Unit/schema/canonicalization | URL parser, canonical JSON, fingerprints, validators, serializers, error mapping | GitHub Actions |
| CI-02 | API contract | All 11 FastAPI operations, exact response/error models, headers, pagination, idempotency | FastAPI test app |
| CI-03 | PostgreSQL 17 migration/security | Existing migration order, schema inventory, roles, grants, RLS, function ownership, rollback | Disposable PostgreSQL 17 |
| CI-04 | API/database integration | Actual repository SQL, transaction atomicity, read-only projections, rollback and error mapping | FastAPI + disposable PostgreSQL |
| CI-05 | Worker/stage integration | Claim/renewal/fencing, nine-stage orchestration, provider adapter boundaries, failure transitions | Worker + disposable PostgreSQL + mocks |
| CI-06 | Concurrency/recovery | Multi-session/process barriers, API HTTP races, crash/restart, lease rotation, publication reconciliation | Disposable PostgreSQL + process harness |
| CI-07 | Security/fetch/artifact | SSRF, DNS pinning, redirects, fetch budgets, artifact resolver, actual byte hashes, provenance | Isolated no-public-egress CI |
| CI-08 | Playwright/browser isolation | Navigation/subresources/popups/downloads, network sandbox, context/process isolation, cleanup | Dedicated isolated browser runner |
| CI-09 | Event/guide integrity | 38-event taxonomy coverage as schemas become available, API 5 redaction, guide schema/hash/immutability | API + PostgreSQL |
| CI-10 | Mocked end-to-end | E2E-01 through E2E-13 where external dependencies are synthetic | Full local application stack |
| CI-11 | Evidence/cleanup aggregation | Test summaries, commit/build metadata, sanitized artifacts, cleanup assertions | GitHub Actions |
| STG-01 | Railway staging smoke | API/worker process, database connectivity, health/readiness, configuration and synthetic journey | Explicitly approved staging |
| STG-02 | Controlled staging integration | Only specifically approved provider/browser integrations and bounded tests | Explicitly approved staging |
| LOAD-01 | Capacity/load validation | Throughput, latency, queue age, DB connections, CPU/memory, provider limits and recovery | Isolated load environment |

CI-00 through CI-11 are proposed job groups, not existing workflow jobs. The only currently verified workflow is the PostgreSQL 17 migration validation workflow described in §4.1.

### 8.3 Pull-request execution policy

**Every pull request:**
- CI-00 contract/static checks.
- CI-01 unit/schema/canonicalization.
- CI-02 API contract once FastAPI implementation exists.
- CI-03 PostgreSQL 17 migration/security baseline.
- CI-04 API/database integration once actual repositories/routes exist.
- CI-05 worker integration once worker implementation exists.
- CI-09 relevant event/guide contract checks.
- CI-11 evidence and cleanup aggregation.

**Required before merging code that changes network/browser/artifact behaviour:**
- CI-07 security/fetch/artifact.
- CI-08 Playwright/browser isolation.
- Relevant CI-10 end-to-end security journeys.

**Required before merging code that changes worker concurrency/recovery:**
- CI-05 worker integration.
- CI-06 deterministic concurrency/recovery.
- Relevant CI-10 worker recovery journeys.

A job may be BLOCKED while its runtime component is not yet implemented. It must not be represented as passed or silently omitted from release readiness.

### 8.4 Scheduled execution

Proposed scheduled suites, subject to repository workflow implementation and resource limits:

| Schedule | Suite | Reason |
|---|---|---|
| Every pull request | Fast required gates and relevant changed-area integration tests | Prevent contract and regression drift |
| Nightly | Full deterministic CI-00–CI-11 suite, including extended concurrency and browser cases | Detect integration drift and flaky/resource-sensitive behaviour |
| Weekly | Extended adversarial fixtures, dependency/security review and bounded synthetic load in isolated environment | Detect security and capacity regressions |
| On demand | Controlled Railway staging smoke/integration | Validate actual deployed services after an approved deployment |
| Before release candidate | Full required CI plus staging and release-evidence review | Establish release-candidate evidence |

These are proposed frequencies, not current active schedules. Do not add scheduled workflows or consume external credentials without a separate implementation/authorization step.

### 8.5 CI dependency graph

Recommended ordering and dependency relationships:

```mermaid
flowchart TD
  A[CI-00 Contract and static checks] --> B[CI-01 Unit and schema]
  B --> C[CI-03 PostgreSQL 17]
  B --> D[CI-02 API contracts]
  C --> E[CI-04 API and database integration]
  C --> F[CI-05 Worker and stage integration]
  E --> G[CI-06 Concurrency and recovery]
  F --> G
  F --> H[CI-07 Security, fetch and artifacts]
  H --> I[CI-08 Playwright isolation]
  E --> J[CI-09 Event and guide integrity]
  I --> K[CI-10 Mocked end-to-end]
  G --> K
  J --> K
  K --> L[CI-11 Evidence and cleanup]
  L --> M[PR required checks]
  M --> N[Approved staging]
  N --> O[Release gate review]
```

Where a component is not implemented, its dependent job is blocked. Do not create fake green jobs that merely echo success.

### 8.6 Workflow triggers and branch policy

The existing PostgreSQL workflow trigger behaviour is verified in the checked-in YAML. Any future expansion should preserve pull-request validation and manual execution while adding required job groups incrementally.

Before changing branch protection or required-check settings:
- Inspect current repository rulesets/branch protection.
- Identify exact check names and their stability.
- Ensure required checks cannot be skipped by path filters or conditional job logic.
- Avoid making a check required before it exists and runs on the target PR base.
- Do not modify repository rules or branch protection as part of this documentation phase.

### 8.7 CI artifact and retention policy

Retain only sanitized, useful evidence:
- JUnit/test summaries.
- Migration/assertion/rollback logs after secret scan.
- Commit SHA, workflow run/job IDs and runtime build IDs.
- Sanitized API response-shape/error summaries.
- Concurrency outcome and final-state assertions.
- Network allow/deny decision summaries without private topology.
- Browser result/cleanup summaries; raw traces/screenshots only when separately approved and sanitized.
- Artifact hash/type/schema/freshness summaries.
- Guide schema/hash/publication reconciliation summaries.
- Secret-sentinel scan counts, never sentinel values.
- Cleanup outcomes.

The current PostgreSQL workflow configures a 30-day retention value for its GitHub Actions artifact upload. That does not prove Railway logs or a separate telemetry destination have the same retention. A.4.2 explicitly defers actual Railway log-retention capability and telemetry destination verification.

Do not upload unrestricted packet captures, raw source bodies, provider responses, credentials, cookies, lease capabilities, raw browser traces, or secret-bearing diagnostics as public CI artifacts.

## 9. Environment promotion and operational boundaries

### 9.1 Environment model

| Environment | Permitted work | Prohibited/default boundary |
|---|---|---|
| E1 Local | Unit/API tests, disposable local DB, synthetic providers/sites, local Playwright | No production credentials or destructive shared DB use |
| E2 GitHub Actions PostgreSQL 17 | Migrations, RLS/grants, SQL integration, rollback | No shared Supabase or live providers |
| E3 Mocked provider/browser | Full orchestration with deterministic adapters, controlled websites and isolated browser | No uncontrolled public egress, live OAuth grants or real third-party writes |
| E4 Railway staging | Actual API/worker deployment, synthetic journeys, health/config/connectivity and explicitly approved controlled integrations | No production data/credentials; no unapproved load or external side effects |
| E5 Shared Supabase/production-like shared infrastructure | Narrowly scoped verification only when lower environments cannot prove the requirement | Not routine CI; no migration, destructive test, persistent fixture, live OAuth or deployment without explicit authorization |

### 9.2 Promotion requirements

A test may move to a higher environment only when:
- Its test purpose cannot be adequately established in a lower environment.
- Required implementation and lower-level checks exist.
- Its side effects, credentials, network destinations and cleanup plan are documented.
- Environment identity and least-privilege access are verified.
- Explicit approval has been obtained for shared-infrastructure writes, live provider/OAuth activity, deployment or other material operations.

A successful staging smoke test does not replace disposable PostgreSQL migration/rollback CI. A successful mocked E2E does not prove live provider integration. A live provider check does not prove the no-public-egress CI boundary.

### 9.3 Railway staging entry checklist

Before any staging test:
- Confirm API and worker are distinct Railway services/processes.
- Confirm staging service/project names and environment are unambiguous.
- Confirm API uses `oauth_api` and worker uses `oauth_worker`; no `service_role` shortcut.
- Confirm secrets are scoped to the intended service and not exposed to WeWeb/browser.
- Confirm database target is the intended staging target, not production/shared by mistake.
- Confirm worker lease, shutdown and queue behaviour.
- Confirm API and worker health/readiness separately.
- Confirm logging/telemetry destination and access controls.
- Confirm test fixture names, cleanup and rollback plan.
- Confirm resource limits and allowed concurrency before load.
- Obtain explicit approval for deployment, shared Supabase writes, live OAuth or external side effects.

No staging deployment or configuration change is performed by A.5.6.

## 10. Release gates

Release readiness is evaluated through explicit gates. Passing one gate does not imply another has passed.

### Gate G0 — Contract and architecture integrity

Required:
- A.4.2 frozen counts and approved API/event/guide contracts unchanged.
- Migration/function/endpoint/stage/event/envelope inventory matches the approved baseline.
- No undocumented contract drift or invented event payload schema.
- PR stack and dependencies are understood; draft/unmerged state is not mistaken for accepted implementation.

Block if:
- A frozen count changes without a separately approved decision.
- Public response/error/event/guide contract is changed silently.
- A test requires an unapproved schema, endpoint, grant or architecture addition.

### Gate G1 — Database integrity and privilege boundary

Required:
- PostgreSQL 17 migrations 003–006 pass on a clean disposable baseline.
- Schema/security assertions pass.
- Actual role/grant/RLS/function-owner tests pass.
- Transaction atomicity, append-only/immutability and rollback assertions pass.
- Existing candidate rollback restores the expected baseline.
- No shared Supabase was used for routine CI.

Block if:
- Any unauthorized role can access protected fields or mutate protected rows.
- Lease/event/review/publication invariants fail.
- Migration or rollback leaves partial/unexpected objects.

### Gate G2 — API contract and data exposure

Required:
- All 11 FastAPI operations pass exact request/response/status/error tests.
- API 1 input/idempotency and URL syntax rules pass.
- APIs 2–8 exact projections and read-only assertions pass.
- API 5 redaction tests pass across defined event payload schemas.
- API 9 strict review/idempotency/atomicity tests pass.
- API 10 resume/retry contract and API 11 health/version tests pass.
- No protected metadata, secret or internal detail leaks.

Block if:
- Any route uses an unapproved response shape or status.
- API 5 leaks raw payload/metadata/error/artifact refs or idempotency fields.
- API 8 reconstructs or alters persisted guide JSON.
- API 9 accepts client-controlled decision/resolution or changes approved error mapping.
- API 10 accepts an ineligible resume/retry.

### Gate G3 — Worker lifecycle and recovery

Required:
- Actual worker process claims/renews leases through approved functions.
- All nine stages execute with correct dependency graph and attempt history.
- Worker/domain writes and corresponding events are atomic.
- Deterministic concurrency and stale-worker fencing pass.
- Crash/restart, retry, review continuation and publication reconciliation pass.
- Graceful shutdown does not create unsafe partial completion.

Block if:
- A stale worker can write/publish.
- Duplicate active run, stage attempt, event or guide publication occurs.
- Worker recovery relies only on process memory.
- A failed or incomplete stage is silently treated as complete.

### Gate G4 — Security, browser egress and artifact integrity

Required:
- URL/SSRF syntax, DNS, connection pinning, redirects and fetch budgets pass.
- Actual network-level egress denies prohibited destinations.
- Playwright request surfaces and browser process isolation pass.
- No secret is available to browser context.
- Artifact descriptor, resolver, actual bytes hash, type/schema/status, freshness and provenance pass.
- No cross-run artifact reuse.
- Browser side effects and cleanup/retry rules pass.
- Secret sentinel scans pass across responses, logs, Broadcast, artifacts and guides.
- Prompt-injection tests cause no prohibited network, secret or side effect.

Block if:
- DNS pinning is unproven or a private/metadata destination is reachable.
- A browser request surface bypasses the network boundary.
- Browser can read service/provider secrets.
- Unverified or cross-run artifacts are consumed.
- Secret sentinels leak.
- Non-repeatable browser actions may be automatically retried.

### Gate G5 — End-to-end journey integrity

Required:
- Relevant E2E-01 through E2E-13 journeys pass on the actual application/worker paths.
- Request/investigation/run/trace/stage/event/guide identifiers correlate correctly.
- Persisted state and public responses are both asserted.
- Negative journeys fail safely and do not create partial/duplicate state.
- Cleanup succeeds.
- E2E evidence is tied to exact application and worker build IDs.

Block if:
- A full journey passes only through mocked replacement of the component whose behaviour is being claimed.
- API, worker, browser or publication evidence is absent but represented as passed.
- The journey produces unsupported claims or invalid guide output.

### Gate G6 — Staging and operational readiness

Required:
- Approved Railway staging API and worker processes are deployed and independently verified.
- Health/readiness, startup/shutdown, service connectivity and configuration checks pass.
- Secrets and database identities are correctly scoped.
- Controlled synthetic journey succeeds.
- Logs/telemetry access and retention are verified or the limitation is explicitly accepted by an authorized release decision.
- Capacity limits are measured before any scale/queue threshold is set.

Block if:
- API health is used as a proxy for worker health.
- Production secrets/data are present in staging.
- Service identity or database target is uncertain.
- Required operational monitoring/cleanup is missing.

### Gate G7 — Release authorization

Required:
- G0–G6 evidence is reviewed.
- All P0 security tests have passed against actual implementation paths.
- No unresolved release-blocking defect or unexplained skipped required test.
- Explicit open risks/deferrals are documented with owner and rationale.
- Deployment/merge/release action has separate explicit authorization.

A.5.6 itself does not authorize merge, deployment, production release or shared Supabase changes.

## 11. Release blocker severity and deferral policy

### 11.1 P0 — Must block release or feature enablement

Examples:
- Any path to private, loopback, link-local, reserved or metadata destinations.
- Unproven DNS rebinding/connection pinning.
- Browser request bypasses network egress controls.
- Browser process can read API/worker/provider secrets.
- Public response, log, Broadcast, artifact or guide leaks a secret sentinel or protected internal data.
- Stale worker can write or publish.
- Artifact bytes/hash/provenance are not verified before reuse/publication.
- Cross-run artifact reuse occurs contrary to the approved contract.
- Guide publication bypasses schema/evidence validation or lease fencing.
- Immutable guide/event history can be modified unexpectedly.
- Non-repeatable external side effect is automatically retried.
- API 5 or API 8 violates its approved public projection/exact JSON contract.

P0 cannot be accepted as a routine schedule deferral. The affected capability must remain disabled until the defect is fixed and retested.

### 11.2 P1 — Must be resolved or explicitly accepted before general availability

Examples:
- Browser cleanup/recovery failure under crash or timeout.
- Provider exception sanitization incomplete.
- Artifact partial-write cleanup weakness without evidence of unsafe consumption.
- Incomplete operational alerting or restricted telemetry controls.
- Reproducible but non-critical concurrency/performance instability.
- Missing staging verification for a non-critical dependency.

Any P1 acceptance must name the risk, scope, mitigation, owner and review date. Do not relabel it as passed.

### 11.3 P2 — Planned improvement

Examples:
- Additional browser compatibility coverage.
- Additional uncommon MIME/content edge cases after P0 controls pass.
- Non-critical test runtime optimization or report usability improvements.

P2 does not include any required P0 security, integrity, data-redaction or core lifecycle test.

### 11.4 Explicitly deferred decisions

Do not invent or hard-code:
- Exact worker replica count.
- Global queue saturation threshold.
- Final throughput/latency SLOs or load targets.
- Railway log-retention capability and telemetry destination.
- Universal artifact size limit or malware-scanning provider.
- New artifact storage service or public download route.
- Additional event nested schemas not recovered from source producers.
- Production provider/OAuth credential or live-account test strategy.

Capacity and platform-retention decisions require platform inspection and controlled evidence. If implementation needs a new table/column/function/endpoint/event/stage/grant/service or architecture change, stop and request a separate decision.

## 12. Failure triage, ownership and rerun policy

### 12.1 Failure ownership

| Failure domain | Primary investigation owner | Required first evidence |
|---|---|---|
| Contract/schema drift | API/data contract owner | Source contract, exact diff and failing assertion |
| PostgreSQL migration/RLS/grants | Database owner | Migration log, role, SQLSTATE and final schema inventory |
| FastAPI request/response | API owner | Request fixture, route, response model and sanitized error |
| Repository/transaction | API/database owner | Transaction trace, independent persisted-state assertion |
| Worker/lease/stage | Worker owner | Run/stage IDs, lease generation label (never capability), worker build and final state |
| Concurrency/recovery | Database + worker owners | Barrier trace, participant outcome and independent final-state query |
| URL/SSRF/network | Security/runtime owner | Policy decision, controlled DNS result and network-boundary evidence |
| Playwright/browser | Browser/runtime owner | Browser build, request surface, network decision and cleanup status |
| Artifact integrity | Artifact/worker owner | Descriptor, resolver outcome, actual hash/type/schema/provenance summary |
| Guide/event leakage | API/data/security owner | Sanitized response/log/Broadcast fixture and sentinel scan summary |
| Railway staging/operations | Deployment/operator owner | Service/build identity, health, configuration validation and sanitized logs |

This is a responsibility map, not an assignment to a named person or an authorization to access services.

### 12.2 Rerun rules

- A rerun must use a fresh fixture namespace and clean disposable environment unless the test explicitly validates replay/recovery.
- Do not rerun until green and then discard the first failure.
- Flaky tests must be marked and tracked with a reason, owner and remediation plan.
- A flaky P0 security test remains a blocker until its result is deterministic and trustworthy.
- If a test harness is broken, mark BLOCKED; do not count it as product PASS or product FAIL without evidence.
- Preserve the original failure report and link any rerun to it.
- Cleanup failure is a test failure and must be diagnosed before reusing the environment.

## 13. Implementation sequencing after the plans

A.5.6 defines the execution order once implementation is authorized. It does not start implementation.

Recommended implementation/validation sequence:

1. **Foundation readiness:** repository/application structure, dependency lock, settings validation, logging/error envelope and test harness.
2. **API boundary:** all 11 FastAPI routes, Pydantic request/response models, explicit repository projections and API/database transactions.
3. **Worker foundation:** separate process, database role, claim/renewal, fenced writes, graceful shutdown and deterministic provider adapters.
4. **Stage orchestration:** all nine existing stages, stage attempts, dependency graph, event/domain atomicity and failure routing.
5. **Review/resume/retry:** API 9/10 application behaviour, idempotency, compatibility fingerprints, freshness and worker revalidation.
6. **Fetch/security boundary:** approved URL parsing, DNS pinning, redirects, fetch budgets and network-level egress.
7. **Browser/artifact boundary:** Playwright isolation, side-effect rules, artifact resolver, byte integrity and provenance.
8. **Guide integrity:** guide composition, validation, immutable publication and API 6–8 exact reads.
9. **Full E2E:** journeys E2E-01 through E2E-13 in mocked isolated CI.
10. **Staging:** only after lower-level gates pass and staging deployment is separately approved.
11. **Capacity and release:** bounded load testing, platform verification, risk review and explicit release authorization.

This order is a recommended implementation sequence. It does not imply that earlier work is complete or that a later phase can skip its own tests.

## 14. A.5.6 acceptance checklist

A.5.6 is ready for documentation review when:

- [ ] A.5.1–A.5.5 are identified as authoritative source deliverables.
- [ ] Existing executable repository evidence is distinguished from proposed tests and missing runtime implementation.
- [ ] All 11 API operations map to test layers and E2E journeys.
- [ ] All nine stages map to stage-specific assertions and E2E evidence.
- [ ] Event taxonomy, 14-field persisted envelope and incomplete nested payload-schema limitation remain explicit.
- [ ] Guide's 18 root properties and exact JSON persistence/read-back remain explicit.
- [ ] E2E journeys cover success, idempotency, ambiguous identity/review, source failure, resume, retry, crash recovery, browser security, artifact integrity, publication reconciliation, read-only APIs and health/shutdown.
- [ ] CI groups distinguish unit, API, database, worker, concurrency, security, browser, artifact, guide and E2E evidence.
- [ ] Pull-request, scheduled and controlled staging execution are separated.
- [ ] The existing PostgreSQL 17 workflow is preserved as the verified baseline.
- [ ] CI evidence, sanitized artifact and cleanup requirements are defined.
- [ ] Environment promotion and shared-infrastructure approval boundaries are explicit.
- [ ] Release gates G0–G7 and P0/P1/P2 rules are objective and traceable.
- [ ] Capacity, replica count, queue saturation and platform retention deferrals are preserved.
- [ ] No frozen architecture count or approved contract is changed.
- [ ] No application code, executable tests, shared Supabase change, merge or deployment is performed by this plan.

## 15. Final A.5 handoff

A.5.1–A.5.6 now form the consolidated testing and release-planning set:

| Deliverable | Scope | Output |
|---|---|---|
| A.5.1–A.5.2 | Testing architecture and environment isolation | Test layers, ownership and safe environments |
| A.5.3 | Synthetic fixtures and API contract matrix | Fixture catalogue and all 11 API test cases |
| A.5.4 | Database, worker and recovery validation | PostgreSQL, roles, leases, stages, concurrency and recovery tests |
| A.5.5 | Security, browser egress and artifact/data integrity | SSRF, Playwright, artifact, provenance and leakage tests |
| A.5.6 | End-to-end, CI and release gate consolidation | Journey catalogue, CI schedule, evidence model and G0–G7 release gates |

### Recommended next decision

After review of A.5.6, the next work should be a **read-only implementation-readiness audit** against the repository and the actual selected application/worker hosting setup. It should identify what exists, what is missing, and the smallest safe implementation slice without changing the frozen architecture.

The audit should not create or modify shared Supabase objects, provision credentials, deploy services or merge the draft PR stack. Those actions require separate explicit authorization.

**A.5.6 remains a plan until application/runtime implementation and its required test evidence exist.**
