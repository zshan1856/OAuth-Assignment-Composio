# Phase A.5.4 — Database, Worker and Recovery Validation Plan

Status: **Proposed validation plan.** This document defines the database, worker-lifecycle, concurrency and recovery evidence required to validate the frozen A.4.2 architecture. It is a test specification, not an implementation report. Existing SQL/CI evidence is identified separately from application and worker runtime coverage that does not yet exist.

It does not authorize a schema change, shared Supabase migration, application implementation, production credential use, merge or deployment.

## 1. Purpose and scope

A.5.4 converts the approved data model and lifecycle contracts into an executable validation plan for:

1. PostgreSQL schema, constraints, roles, RLS, grants, functions and triggers.
2. API/worker privilege separation and transaction ownership.
3. Queue claiming, worker leases, fencing and stale-worker rejection.
4. The nine-stage investigation lifecycle and stage-attempt history.
5. Event append, idempotency, ordering, causal relationships and atomic domain writes.
6. Review pause/resolution/continuation.
7. Same-run resume and new-run retry.
8. Failure handling, process interruption, restart and publication reconciliation.
9. Concurrency, race conditions and cleanup integrity.

A.5.3 defines synthetic fixture families and API-level test cases. This document specifies the database/worker execution paths those fixtures must exercise. A.5.5 will address security, URL/browser egress and artifact/data-integrity adversarial coverage in greater depth; A.5.6 will consolidate E2E, CI and release gates.

## 2. Governing contracts and architecture constraints

### 2.1 Authoritative repository documents

The following checked-in documents are the source of truth. This plan must not silently replace their decisions:

- `docs/phase_a4_2_implementation_contract_freeze.md`
- `docs/phase_a5_1_2_testing_architecture_and_environment.md`
- `docs/phase_a5_3_synthetic_fixtures_and_api_contract_test_matrix.md`
- `docs/api10_explicit_resume_contract.md`
- `docs/api10_resume_compatibility_and_artifact_reuse.md`
- `docs/api10_compatibility_implementation_test_plan.md`
- `docs/api9_review_input_validation_contract.md`
- `docs/api5_run_event_history_redaction_contract.md`
- `docs/api6_8_guide_read_contract.md`
- `docs/event_payload_contract_matrix.md`
- `docs/operational_security_policy_proposal.md`

The migration and rollback candidates are in `db/migrations/` and `db/rollback/`. Existing database tests are in `tests/sql/`; concurrency scripts are in `tests/concurrency/`; the current workflow is `.github/workflows/postgres17-validation.yml`.

### 2.2 Frozen architecture counts

Every test in A.5.4 must preserve:

| Contract item | Frozen count |
|---|---:|
| OAuth tables | 9 |
| Callable `private.oauth_*` database functions | 5 |
| Public API operations | 11 |
| Investigation stages | 9 |
| Event types | 38 |
| Persisted event-envelope fields | 14 |
| Published guide root properties | 18 |

The nine existing tables are:

1. `oauth_applications`
2. `oauth_investigations`
3. `oauth_investigation_runs`
4. `oauth_investigation_stage_runs`
5. `oauth_investigation_events`
6. `oauth_guide_sources`
7. `oauth_evidence_claims`
8. `oauth_test_runs`
9. `oauth_guide_versions`

The five existing callable database functions are:

- `private.oauth_claim_next_run`
- `private.oauth_renew_run_lease`
- `private.oauth_append_event`
- `private.oauth_publish_guide`
- `private.oauth_respond_to_review`

Migration 004 also introduces an internal append-only trigger guard named `private.guard_run_resume_requests_append()`; it is not a sixth callable `oauth_*` runtime function. Migration 006 replaces the implementation of the existing review-response function without changing its signature.

The three database roles remain distinct:

- `oauth_api`: FastAPI request/repository identity.
- `oauth_worker`: worker identity for claim, lease and fenced work.
- `oauth_function_owner`: NOLOGIN owner for the approved SECURITY DEFINER database functions.

Do not collapse these identities, grant broad table privileges for convenience, use Supabase `service_role` as a runtime shortcut, or give WeWeb/browser code direct database/worker credentials.

### 2.3 Frozen nine-stage pipeline

The stage names and order remain:

1. `application_resolution`
2. `documentation_discovery`
3. `managed_oauth_lookup`
4. `evidence_extraction`
5. `test_planning`
6. `browser_execution`
7. `guide_composition`
8. `guide_validation`
9. `guide_publication`

The worker executes the existing stages; this plan does not add a stage or redefine the approved dependency graph.

## 3. Existing evidence baseline and limitations

### 3.1 Existing PostgreSQL 17 workflow

The checked-in GitHub Actions workflow currently:
1. Starts a disposable PostgreSQL 17.11 service.
2. Bootstraps the required pre-existing schema/extension/role baseline.
3. Applies candidate migrations 003, 004, 005 and 006.
4. Runs schema, role, grant, RLS and security assertions.
5. Runs API 1 and API 10 database smoke tests.
6. Runs database runtime smoke tests.
7. Runs API 6–8 and API 2–3 read-projection smoke tests.
8. Runs worker-claim and API 10 resume concurrency scripts.
9. Runs Python canonicalization tests.
10. Applies rollback candidates in reverse order and verifies baseline restoration.
11. Uploads logs as workflow artifacts.

This is useful disposable-database evidence. It is not evidence that FastAPI routes, a Python worker service, Playwright orchestration, real provider adapters, Railway deployment or complete end-to-end journeys have been implemented.

### 3.2 Current test files and what they prove

| Existing test | Current evidence | What it does not prove |
|---|---|---|
| `tests/sql/bootstrap.sql` | Creates disposable baseline prerequisites | Production environment correctness |
| `tests/sql/assert_migration.sql` | Table/function inventory, RLS, policies, role attributes, function ownership and selected grants | Every runtime query or application authorization path |
| `tests/sql/assert_rollback.sql` | Candidate OAuth objects/roles removed and baseline preserved | Recovery from a real deployed migration incident |
| `tests/sql/api1_application_identity_smoke.sql` | API-generated IDs, immutable create snapshot, API cannot create/link canonical application, worker identity link and uniqueness guard | FastAPI request validation, URL fetch/SSRF, actual worker process |
| `tests/sql/api10_resume_smoke.sql` | Resume transition eligibility, append-only history, replay/duplicate-key rejection, pending-review and stale-run rejection | FastAPI request parsing, retry endpoint implementation, fingerprint/artifact runtime |
| `tests/sql/runtime_smoke.sql` | Database claim/renewal, event append/replay/conflict, guide publication and review response database lifecycle | Full stage orchestration, real worker crash/restart or API HTTP behaviour |
| `tests/sql/api2_3_investigation_read_smoke.sql` | API-role list/detail database projections | Actual FastAPI route/query validation |
| `tests/sql/api6_8_guide_read_smoke.sql` | Guide metadata/history/exact JSON database projections | Full API serializer, guide validation engine or real guide composition |
| `tests/concurrency/worker_claim_race.sh` | Two PostgreSQL sessions contend to claim one queued run; lease renewal/fence rejection | Multiple deployed worker processes or a fully deterministic race harness |
| `tests/concurrency/api10_resume_race.sh` | Two database sessions race a direct API-role resume transition; one history entry persists | Concurrent HTTP requests through FastAPI |
| `tests/test_review_request_canonicalization.py` | Pure Python canonicalization and review input helper cases | Full Pydantic/FastAPI/database integration |

### 3.3 Known concurrency-harness limitation

The current shell race scripts coordinate contention partly with fixed `sleep`/`pg_sleep` delays. The architecture document explicitly requires synchronization barriers rather than arbitrary sleeps as the sole proof of race ordering.

Therefore:
- Preserve the existing scripts as current baseline regression evidence.
- Treat their timing as a limitation, not as the final deterministic race proof.
- Replace or supplement timing assumptions with explicit test barriers (for example, a test-controlled advisory lock or barrier table in the disposable database, plus process coordination).
- Assert the intended interleaving was actually reached before asserting the race outcome.
- Do not add barrier objects to the production schema; test-only coordination must be created and removed in the disposable test database.

The existing worker claim test also verifies the database function directly, not two full worker application instances. The existing API 10 race invokes direct SQL updates as `oauth_api`, not concurrent HTTP requests. Those are valid database-level tests but must be labelled accurately.

## 4. Database integrity and security validation matrix

### 4.1 Schema inventory and migration order

| Test ID | Test | Expected result |
|---|---|---|
| DB-001 | Apply migration 003 to a clean disposable PostgreSQL 17 baseline | Exactly the nine intended OAuth tables and five callable `oauth_*` functions are present |
| DB-002 | Apply migration 004 after 003 | Existing run table receives the approved `resume_requests` JSONB column, policy, trigger and internal guard; no new table or callable OAuth function |
| DB-003 | Apply migration 005 after 004 | Only the two approved API-generated UUID INSERT column grants are added |
| DB-004 | Apply migration 006 after 005 | Existing `oauth_respond_to_review` signature is replaced; function count/signature remain frozen |
| DB-005 | Apply migrations out of order or without prerequisites | Fail closed; no partially applied migration |
| DB-006 | Reapply a migration already present | Preflight rejects the duplicate/ambiguous state; no silent reconciliation |
| DB-007 | Inspect all OAuth table columns/types/nullability/defaults | Match the approved migration and contract; no accidental schema drift |
| DB-008 | Inspect indexes, unique constraints, foreign keys and CHECK constraints | All frozen constraints exist and enforce the intended identity, run, event and guide relationships |
| DB-009 | Inspect function signatures, owners, SECURITY DEFINER status and search_path | Exact approved signatures/owners/security attributes; no unsafe search path |
| DB-010 | Inventory views, policies, triggers and non-`oauth_*` objects | Approved narrow review view and policies exist; no unapproved object/count drift |

Migration tests must run against PostgreSQL 17, not SQLite or an in-memory substitute.

### 4.2 Role separation and least privilege

Test using actual `SET SESSION AUTHORIZATION` identities (or independent connections authenticated as the relevant roles), not merely application-level mocks.

| Test ID | Actor | Attempt | Expected result |
|---|---|---|---|
| DB-011 | `oauth_api` | Read approved investigation/application/list/detail projections | Allowed only for granted columns and approved read surfaces |
| DB-012 | `oauth_api` | Read run metadata, worker ID, lease capability/generation or protected internals | Denied |
| DB-013 | `oauth_api` | Insert canonical application or update investigation application link | Denied |
| DB-014 | `oauth_api` | Insert investigation/run using API-generated UUID columns | Allowed only through approved column grants and valid insert shape |
| DB-015 | `oauth_api` | Directly insert/update/delete event rows or guide-version rows | Denied; use approved database function path |
| DB-016 | `oauth_api` | Claim/renew worker lease | Denied |
| DB-017 | `oauth_api` | Execute review response function | Allowed; function independently requires session_user oauth_api |
| DB-018 | `oauth_api` | Update API 10 resume columns without a valid append-only request record | Denied by grants/policy/trigger |
| DB-019 | `oauth_worker` | Claim and renew a run lease | Allowed through approved functions |
| DB-020 | `oauth_worker` | Claim or renew using wrong worker ID, generation or capability | Denied |
| DB-021 | `oauth_worker` | Directly insert/update/delete append-only events or immutable guide versions | Denied |
| DB-022 | `oauth_worker` | Write a fenced stage/domain row with a valid active lease | Allowed only where the existing worker grants and row ownership checks permit |
| DB-023 | `oauth_worker` | Mutate another run's stage/domain rows or use mismatched run/stage IDs | Denied |
| DB-024 | `oauth_function_owner` | Login/connect as runtime service | Impossible; role remains NOLOGIN |
| DB-025 | `anon`, `authenticated`, `service_role` | Read OAuth private records using default Supabase roles | Denied as specified by the migration baseline |
| DB-026 | Any runtime role | Create objects in `private` or change role attributes | Denied |

The exact column-level privileges and policy conditions must be asserted from the migrations. Do not infer that a table-level SELECT/UPDATE grant exists from one successful column-level query.

### 4.3 Row-level security, ownership and referential integrity

| Test ID | Invariant | Negative/positive cases |
|---|---|---|
| DB-027 | RLS enabled on all nine OAuth tables | Verify `relrowsecurity` and policy inventory |
| DB-028 | API read policies remain consistent with the approved public prototype model | Allowed read projection; protected columns remain inaccessible |
| DB-029 | Worker row policies bind writes to the active leased run | Valid run succeeds; unrelated run fails |
| DB-030 | Stage row belongs to its parent run | Correct composite FK succeeds; mismatched run/stage pair fails |
| DB-031 | Source/evidence/test rows belong to the same investigation and run | Matching ownership succeeds; cross-run or cross-investigation link fails |
| DB-032 | Guide version source run belongs to its investigation | Matching pair succeeds; mismatched pair fails |
| DB-033 | Event stage and parent references belong to the same run | Valid same-run references succeed; cross-run references fail |
| DB-034 | Canonical application identity is unique | Duplicate `identity_key` fails; distinct verified identity keys succeed |
| DB-035 | One active run per investigation | Concurrent queued/running/needs_review insertion or transition cannot produce two active runs |
| DB-036 | Run number is unique and positive per investigation | Duplicate/invalid run number rejected |
| DB-037 | Stage attempt number unique and positive per run/stage | Duplicate or zero/negative attempt rejected |
| DB-038 | Event sequence is unique and positive per run | Duplicate or non-positive sequence rejected |
| DB-039 | Event idempotency key unique per run | Duplicate key is handled as replay/conflict, not duplicate row |
| DB-040 | Guide version number unique and positive per investigation | Duplicate/invalid version rejected |

### 4.4 Append-only and immutable record validation

| Test ID | Record | Required proof |
|---|---|---|
| DB-041 | Investigation creation response | Creation-time `create_response_json` remains unchanged after worker identity resolution |
| DB-042 | API 10 resume history | Exactly one new record appended; all existing entries byte/value-equivalent and in the same order |
| DB-043 | Persisted events | No direct UPDATE/DELETE; function replay returns original event identity/sequence |
| DB-044 | Event replay with same key and same logical content | Original event ID and sequence returned; no duplicate event |
| DB-045 | Event replay with same key and different content | Conflict; no new event or sequence increment |
| DB-046 | Published guide versions | Existing version JSON/hash/number/source run cannot be mutated or replaced |
| DB-047 | Published guide revision | New version row created; prior version remains unchanged |
| DB-048 | Stage attempt history | A later attempt is inserted; prior attempts and their linked domain rows remain unchanged |
| DB-049 | Source/evidence/test provenance | New attempt's records link to that exact stage attempt; no mixing with earlier attempt IDs |

### 4.5 Transaction and rollback invariants

Every multi-record operation must be tested as an atomic unit. Inject failures at each meaningful boundary using test-only fault injection in the repository/worker adapter; do not add production schema fields solely for testing.

| Test ID | Operation | Injected failure | Expected persisted state |
|---|---|---|---|
| TX-001 | API 1 create | After investigation insert, before run insert | No investigation, run, event or idempotency snapshot persists |
| TX-002 | API 1 create | After run insert, before creation event/response snapshot | Entire create transaction rolls back |
| TX-003 | Event + domain write | After source/evidence/test row write, before event append | Both domain row and event-side effects roll back |
| TX-004 | Event + domain write | Event append succeeds, later domain write fails | Event, sequence increment and domain row all roll back |
| TX-005 | Review response | After review state update, before event/snapshot persistence | Review state, event and idempotency snapshot roll back |
| TX-006 | API 10 resume | After run transition, before resume history append completes | Run remains failed; no partial history entry |
| TX-007 | Guide publication | Before immutable version insert | No published guide row or terminal publication event |
| TX-008 | Guide publication | After version insert but before transaction commit | No partially published version remains |
| TX-009 | Any operation | Connection/process lost before commit | PostgreSQL rollback semantics leave no partial transaction |
| TX-010 | Any operation | Client loses connection after commit | Retry/reconciliation returns the already committed result; no duplicate side effect |

The exact transaction boundaries must be taken from the implemented repository/function call sequence. Tests must not simulate rollback by manually deleting rows after the operation and then claim the transaction was atomic.

## 5. Worker lifecycle and lease validation

### 5.1 Claim/lease invariants

The worker obtains work through `private.oauth_claim_next_run(worker_id, lease_seconds)`. Lease renewal uses `private.oauth_renew_run_lease(run_id, worker_id, lease_generation, lease_capability, lease_seconds)`.

The approved lease duration is bounded to 30–3,600 seconds. The raw capability is returned only to the worker process and must never be persisted or exposed through public API, event payload, log, telemetry or browser state. The database stores only the approved capability digest/fenced state.

| Test ID | Scenario | Expected result |
|---|---|---|
| WK-001 | Claim one eligible queued run | Exactly one run claimed; status becomes running; worker ID, lease expiry, heartbeat and generation are set |
| WK-002 | Claim when no eligible run exists | No run returned; worker remains idle without error |
| WK-003 | Lease duration below 30 seconds | Rejected |
| WK-004 | Lease duration above 3,600 seconds | Rejected |
| WK-005 | Valid worker renews own active lease | Expiry/heartbeat updated; same active generation/capability remains valid as specified by function contract |
| WK-006 | Wrong worker ID renews | Rejected |
| WK-007 | Wrong capability renews | Rejected |
| WK-008 | Stale generation renews | Rejected |
| WK-009 | Expired lease renews | Rejected; expired run is recovered through claim path |
| WK-010 | Old capability used after a new claim | Rejected |
| WK-011 | Claim count and generation | Increment only on valid claim/reclaim; assert exact transition |
| WK-012 | Run becomes terminal | Lease ownership fields cleared as required by table constraints |
| WK-013 | Worker process loses DB connection | No unfenced writes; after expiry, another worker can reclaim |
| WK-014 | Two workers claim one queued run | Exactly one wins; second cannot claim same active lease |
| WK-015 | Two workers claim different queued runs | Both may claim distinct eligible runs without cross-assignment |

Lease tests must assert the persisted row after every transition, not only the function return value.

### 5.2 Fencing all worker writes

A valid claim is not enough: every protected write must prove current ownership. For each write path, test:
- Correct run ID.
- Correct worker ID.
- Current lease generation.
- Correct one-time capability.
- Lease not expired at the authoritative write check.
- Stage/domain/event row belongs to the same run.
- A stale worker cannot write after another worker reclaims the run.

| Test ID | Write path | Expected rejection |
|---|---|---|
| WK-016 | Append event with stale generation | Rejected; no event/sequence change |
| WK-017 | Append event with wrong capability | Rejected |
| WK-018 | Append event for another run | Rejected |
| WK-019 | Update stage attempt with stale ownership | Rejected |
| WK-020 | Insert source/evidence/test row for wrong run | Rejected |
| WK-021 | Complete a stage after lease expiry | Rejected; no terminal event |
| WK-022 | Publish guide after lease loss | Rejected; no guide version |
| WK-023 | Worker A resumes after Worker B reclaimed run | Worker A cannot write any further state |
| WK-024 | Worker A attempts terminal status after lease rotation | Rejected; B's generation remains authoritative |

Where direct table writes are used, the tests must verify the actual RLS policy/grant/trigger path, not assume that calling a helper function covers every write.

## 6. Nine-stage pipeline validation

### 6.1 Common stage-attempt invariants

For all nine stages:
- `attempt_number` is unique and positive within run/stage.
- Stage status is nullable or one of the frozen terminal values (`completed`, `needs_review`, `blocked`, `failed`, `skipped`).
- A started, non-terminal stage is represented by `started_at IS NOT NULL` and `status IS NULL`; do not invent a persisted `running` stage status.
- A terminal stage has `completed_at IS NOT NULL`; null status has null completed_at.
- A retry/re-execution creates a new attempt; it does not rewrite the previous attempt.
- Stage terminal event has the correct causal parent and matching stage/attempt identity.
- Stage-specific domain rows link to the correct `stage_run_id`.
- Worker output and terminal event are committed atomically.
- Downstream stages read only the selected attempt and its output; they must not mix old/new attempts.
- Unknown or missing required stage output is treated as a failure/blocker, not silently coerced.

### 6.2 Per-stage execution matrix

| Stage | Positive execution proof | Failure/interrupt proof | Persisted evidence to inspect |
|---|---|---|---|
| `application_resolution` | Resolve synthetic application identity; create/reuse canonical application only with approved evidence; link investigation | Ambiguous candidate set requests existing review path; no provisional identity or guessed match | Canonical application row, investigation.application_id, stage attempt, event chain |
| `documentation_discovery` | Discover synthetic/controlled sources and record authority/retrieval state | Invalid URL, inaccessible source, timeout or provider error produces controlled outcome; no unsafe fetch | `oauth_guide_sources` rows tied to stage attempt; source events |
| `managed_oauth_lookup` | Resolve synthetic Composio toolkit slug/directory result through deterministic adapter | Missing/ambiguous/stale directory result is represented safely; no invented managed-auth support | Stage output, source/provenance metadata where defined, events |
| `evidence_extraction` | Extract structured synthetic claims from selected sources and managed-auth result | Malformed model output, contradictory claims or missing provenance fails/flags according to stage contract | `oauth_evidence_claims` linked to exact stage attempt; evidence events |
| `test_planning` | Produce structured test plan from current evidence and scenario | Invalid schema, unsupported operation or missing evidence blocks execution | Stage output and any planned test records |
| `browser_execution` | Execute only synthetic, controlled test plan in isolated browser context | Navigation/network denial, timeout, assertion failure, unsafe side effect or browser crash handled by declared policy | `oauth_test_runs`, artifacts and test events |
| `guide_composition` | Compose guide using selected docs/auth/evidence/browser outputs | Missing dependency or invalid generated structure prevents validation/publication | Stage output and provenance references |
| `guide_validation` | Validate complete guide against approved schema/rules; persist validation result | Invalid/missing section, incorrect reference, unsupported schema or score input rejected | Validation stage output and terminal event |
| `guide_publication` | Publish validated guide JSON as immutable version through existing publish function | Invalid lease, validation absent/failed, duplicate/conflicting publication or commit uncertainty handled safely | `oauth_guide_versions` row, hash, version number, source_run_id and publication event |

This table is a test mapping, not a source for new nested event payload definitions. For event types whose nested payload contract is incomplete, use only the migration's known invariants until the actual producer implementation and schema are reviewed.

### 6.3 Stage ordering and dependency validation

Use the approved dependency graph in `docs/api10_resume_compatibility_and_artifact_reuse.md`:

| Stage | Required dependencies |
|---|---|
| application_resolution | None |
| documentation_discovery | application_resolution |
| managed_oauth_lookup | application_resolution |
| evidence_extraction | documentation_discovery, managed_oauth_lookup |
| test_planning | evidence_extraction |
| browser_execution | test_planning |
| guide_composition | documentation_discovery, managed_oauth_lookup, evidence_extraction, browser_execution |
| guide_validation | guide_composition |
| guide_publication | guide_validation |

Required tests:
- A stage does not start until required dependencies are completed and valid.
- Independent documentation and managed-auth branches may progress independently after application resolution.
- Evidence extraction waits for both branches.
- A failed/blocked prerequisite prevents downstream execution.
- A review pause blocks only the approved lifecycle continuation; it cannot be bypassed by scheduling later stages.
- A resumed run re-evaluates dependencies and compatibility before reusing a completed result.
- A changed dependency invalidates only its transitive dependents; independent branches remain eligible if every compatibility rule passes.
- No stage may consume a mixture of output from different attempts.

### 6.4 Attempt selection and history

| Test ID | Scenario | Expected result |
|---|---|---|
| STG-001 | First attempt | attempt_number 1 |
| STG-002 | Re-execute failed stage | attempt_number increments; prior attempt remains immutable |
| STG-003 | Older completed attempt followed by newer failed attempt | Latest attempt is selected; no fallback to older completion |
| STG-004 | Stage rows linked to old and new attempts | New attempt reads only its own source/evidence/test records |
| STG-005 | Stage completed event | Parent is matching stage.started event with same stage and attempt |
| STG-006 | Terminal event committed with output | Output/integrity marker and terminal event atomic |
| STG-007 | Crash before terminal commit | Attempt remains non-terminal or transaction rolls back according to the actual transaction boundary; restart safely reconciles |
| STG-008 | Duplicate terminal event retry | Original event is replayed; sequence is not incremented twice |
| STG-009 | Stage skipped | Only valid when approved orchestration logic records a skipped terminal attempt; downstream rules still enforced |

## 7. Event append and domain-write consistency

### 7.1 Event function invariants

The event append path is `private.oauth_append_event`, called by the worker with the current run/lease identity.

For each event append, assert:
- Exact 14-field persisted envelope structure from the approved contract.
- Event type belongs to the frozen 38-value catalogue.
- Event ID, trace ID, run ID, stage ID and parent ID are valid and correctly related.
- Event sequence is allocated monotonically under the run lock.
- Event idempotency key is unique within the run.
- Same key/same logical event content returns the original event ID and sequence.
- Same key/different content conflicts.
- Causal parent exists in the same run when required.
- Event append and run's last_event_sequence update are atomic.
- A rejected event leaves no sequence gap caused by a partial transaction.
- Raw idempotency key remains internal; API 5 redaction is validated separately at HTTP serializer/repository layer.

### 7.2 Producer payload schema caution

The A.4.2 freeze records that 20 of 38 event types do not yet have complete source-recovered nested payload schemas. The database migration enforces the envelope and selected payload invariants; it does not provide a complete business schema for every producer.

Rules:
- Do not invent missing nested payload schemas.
- For incomplete types, test only the exact envelope and source-grounded partial invariants currently defined.
- Before enabling a producer path, inspect its actual producer code, define the event-specific payload schema, add positive/negative fixtures and validate it against representative producer output.
- Persisted event payload validation and API 5 public redaction are separate test responsibilities.

### 7.3 Domain writes and event append in one transaction

The migration comments specify that source/evidence/test domain rows are repository writes in the same PostgreSQL transaction as `oauth_append_event`. The repository locks the current fenced run, checks idempotency, writes the domain row and then appends the event. If an append unexpectedly replays after a new domain row was inserted, the repository must raise and roll back.

Required tests:
- New source row + source event commit together.
- New evidence claim + evidence event commit together.
- New test run + test event commit together.
- Any validation or append failure rolls back the associated domain row.
- A same-key replay returns original persisted result without duplicating the domain row.
- Same key with changed content conflicts and leaves all rows/sequence unchanged.
- Run lock prevents two concurrent repository writers from both passing the idempotency pre-check.
- Domain row IDs referenced in event payloads are the same IDs persisted in the corresponding tables.

## 8. Review pause, resolution and continuation

Review state is stored in stage-run `review_state` when `stage_run_id` is non-null; investigation-level review state is stored in run metadata `review_state`. API reads use the approved narrow review-state view/projection.

Required database/worker tests:
1. Worker appends `review.required` and persists review state atomically.
2. A blocking review transitions the run to `needs_review` and prevents ordinary downstream work.
3. API 9 accepts only the strict public request contract and derives `resolution`/`decision` server-side.
4. Database function independently validates the normalized four-key completion object.
5. Run row is locked before the stage row (run → stage).
6. First valid response wins under concurrent completion/dismissal attempts.
7. Invalid requests do not mutate review state, append events or consume idempotency keys.
8. Same-key/same-hash replays the exact persisted eight-field response snapshot.
9. Same key/different hash and different key after resolution return the approved conflict.
10. Dismissal records fixed `user_cancelled` semantics; no client dismissal reason is accepted.
11. Review response and event snapshot are committed atomically.
12. The existing review-resumption marker is consumed by the worker claim/continuation path; API 10 is not used to resume a post-review run.
13. A race between review response and `investigation.needs_review` lifecycle event does not erase an accepted continuation marker.
14. Empty stored input definitions may be dismissed but cannot be completed; unsupported stored input types cannot be coerced.

The API 9 unexpected-failure mapping remains HTTP 500. Do not introduce an API 9 HTTP 503 case.

## 9. API 10 resume, retry and compatibility validation

### 9.1 Same-run resume

The latest run is eligible for explicit resume only when:
- Status is `failed`.
- `last_error.retryable=true`.
- No unresolved investigation-level or stage-level review exists.
- The run is the latest run for the investigation.
- Required input/configuration/artifact compatibility checks pass.
- The run is not actively leased.

Expected transition:
- Same run UUID and run number.
- Status changes from failed to queued.
- `execution_mode='resume'`.
- A single append-only resume request record is stored.
- Prior event/stage/domain history remains intact.
- A subsequent worker claim rotates lease generation and capability.
- Only compatible completed stage results from this same run may be reused.

### 9.2 New-run retry

Retry is distinct from resume:
- New run UUID and incremented run number.
- Prior run and all its history remain immutable.
- Pipeline starts fresh.
- No cross-run reuse of stage outputs, stage-run records, source/evidence/test rows or artifact references in this version.
- One-active-run-per-investigation constraint remains enforced.
- Run-number allocation must be serialized.
- Same idempotency key/body replays exact response; changed body conflicts.

### 9.3 Eligibility rejection matrix

| Latest run state | Expected API/worker path |
|---|---|
| failed, retryable true, no pending review, compatible | Same-run resume may be accepted |
| failed, retryable false or missing classification | Reject resume |
| running with valid lease | Reject resume; already executing |
| running with expired lease | Worker claim/reclaim path; not explicit resume |
| needs_review with pending review | Resolve through API 9 |
| needs_review after response | Existing review-resumption marker and claim path |
| partial | Retry, not same-run resume |
| completed or cancelled | Reject resume |

### 9.4 Fingerprint and stage reuse checks

For each stage, validate:
- Canonical JSON serialization is deterministic and rejects NaN/Infinity.
- Effective input and resolved configuration are fully materialized.
- Worker build ID and stage implementation version are immutable identifiers.
- Dependency fingerprints are included in declared dependency order.
- Fingerprint excludes run/attempt/trace/event/idempotency/lease/worker identifiers and non-semantic timestamps.
- Latest attempt only is considered; no fallback to older completed attempt.
- Stage output, component execution projection, artifact manifest and domain projection hashes match.
- Artifact descriptor resolves to exactly one durable object and actual bytes hash correctly.
- Freshness policy and timestamp exist for external documentation and managed OAuth lookup data; missing policy means refetch.
- Browser side effects are classified as read-only, idempotent/retry-safe, cleanup-required or non-repeatable.
- Cleanup-required actions are not repeated until cleanup is independently verified.
- Unknown/non-idempotent side effects are not automatically repeated.
- If compatibility cannot be demonstrated, stage is recomputed or resume rejected according to the approved API 10 preflight contract.

These are application/worker responsibilities. The current database migration does not enforce the complete fingerprint or artifact-integrity algorithm.

### 9.5 Publication reconciliation

Publication must be safe when a worker loses its connection or process after the database commit but before receiving the response.

Test cases:
- Commit a guide version, simulate lost response, restart worker and reconcile the existing version.
- Reconciliation identifies the existing immutable version by the approved investigation/source-run/version/content contract.
- No duplicate guide version is inserted.
- No duplicate publication event/sequence is appended.
- A conflicting content hash is surfaced as an integrity conflict; it is not overwritten.
- If transaction did not commit, retry may perform the publication once.
- Guide JSON and content hash returned after reconciliation equal the committed values.
- A stale worker cannot publish after lease rotation.

Do not solve publication uncertainty by mutating an existing guide version or deleting a duplicate after the fact.

## 10. Process crash, restart and recovery matrix

The worker must be tested as a process, not only as a set of database functions. Use controlled fault injection at the named boundaries and assert durable state after restarting a separate worker process.

| Test ID | Crash/failure point | Expected durable state | Recovery expectation |
|---|---|---|---|
| REC-001 | Worker stops before claiming | Run remains queued | Another worker may claim |
| REC-002 | Worker stops immediately after claim | Run remains running with lease until expiry | Claim path reclaims after expiry and rotates generation/capability |
| REC-003 | Worker loses connection during lease renewal | Renewal outcome treated as unknown; no further writes without a confirmed current lease | Reconnect/reclaim only through approved claim path |
| REC-004 | Worker stops after stage.started event | Stage remains started/non-terminal | Restart selects latest attempt and applies approved resume/failure policy; no duplicate stage.started with a new identity unless new attempt is created |
| REC-005 | Provider adapter times out before output persistence | No completed output/terminal event | Retry only according to classified retryability and stage policy |
| REC-006 | Provider responds but process stops before DB commit | No partial stage/domain/event transaction | Re-execution is safe only if provider/browser side effect classification permits |
| REC-007 | Domain row written, event append fails | Entire transaction rolls back | Retry creates one row and one event |
| REC-008 | Stage output prepared, terminal event not committed | No completed stage visible | Recompute/reconcile; never mark completed without committed output/event |
| REC-009 | Stage completion transaction commits but worker loses acknowledgement | Completed attempt and event persist | On restart detect completion and do not duplicate side effect/event |
| REC-010 | Browser process crashes during read-only test | Test outcome recorded as failed/interrupted according to implementation contract | Retry allowed only when test classified read-only |
| REC-011 | Browser process crashes during cleanup-required test | Side effect/cleanup state remains unresolved | Cleanup must be verified before rerun |
| REC-012 | Browser process crashes during non-repeatable action | Outcome may be uncertain | Do not automatically repeat; stop/escalate through existing failure or review lifecycle |
| REC-013 | Review event committed, worker stops | Run remains needs_review | API 9 response then claim-path continuation |
| REC-014 | Review response commits but client loses response | Review resolved and exact response snapshot persisted | Same-key replay returns exact snapshot |
| REC-015 | Review response races needs_review event | Accepted continuation marker survives | Worker claim path continues once |
| REC-016 | API 10 resume commits but HTTP response is lost | Same run queued and resume record persisted | Same-key replay returns exact accepted response |
| REC-017 | API 10 retry commits but HTTP response is lost | New run exists and response snapshot persists | Same-key replay returns same new run, no second run |
| REC-018 | New worker reclaims expired lease while old process remains alive | New generation/capability authoritative | Old worker writes rejected by every fence |
| REC-019 | Guide publication commits then worker crashes | Immutable guide version exists | Restart reconciles same version without duplicate |
| REC-020 | Guide publication transaction fails before commit | No guide version/event | Retry publication once after revalidation |
| REC-021 | API or worker shuts down gracefully with active lease | No new work claimed during shutdown; in-flight transaction settles or rolls back | Lease expiry/reclaim is safe if worker cannot finish |
| REC-022 | Database unavailable during restart | No false success or unverified writes | Process remains not-ready and retries according to bounded operational policy |

The expected treatment of ambiguous external side effects must follow the approved API 10 side-effect contract. Never assume a timeout proves that an external operation did not occur.

## 11. Concurrency and idempotency test matrix

Use separate PostgreSQL sessions and separate application processes where applicable. Synchronize the race with explicit barriers; assert both participants reached the intended critical section.

| Test ID | Race | Required invariant |
|---|---|---|
| CON-001 | Two workers claim same queued run | Exactly one active lease owner |
| CON-002 | Two workers claim separate queued runs | No duplicate claim; each owns distinct run |
| CON-003 | Old worker writes while new worker reclaims expired lease | New generation wins; stale write rejected |
| CON-004 | Lease renewal races lease expiry/reclaim | Only current valid lease may renew/write |
| CON-005 | Two event appends to one run | Unique, gap-free committed sequence order |
| CON-006 | Same event idempotency key, same content | One persisted event; both callers observe same event ID/sequence |
| CON-007 | Same event idempotency key, different content | One winner; other gets conflict; no extra event |
| CON-008 | Two domain writes use same event key | No duplicate domain row from replay |
| CON-009 | Review complete races review dismiss | First valid transaction wins; one review terminal state/event |
| CON-010 | Two review completions race with same key/hash | One mutation; second returns exact stored response |
| CON-011 | Same review key with different hash | Conflict; no second response |
| CON-012 | Review response races needs_review lifecycle event | Continuation marker remains durable |
| CON-013 | Two API 10 resume requests with distinct keys | Exactly one accepted resume record/transition |
| CON-014 | Same API 10 key/body concurrently | One accepted operation; both receive same persisted response |
| CON-015 | Same API 10 key with different body concurrently | One request wins; other conflicts |
| CON-016 | Two retries concurrently | At most one active run; unique incremented run number |
| CON-017 | Resume races retry | Run lock/active-run constraint determines one valid transition; no duplicate active run |
| CON-018 | Two workers attempt same stage attempt completion | Only current lease/attempt may commit terminal output |
| CON-019 | Two guide publications for same investigation/version | Unique version constraint and publication reconciliation prevent duplicate |
| CON-020 | Publication commit acknowledgement lost and retried | Existing immutable version reconciled, not duplicated |

Race-test quality requirements:
- Use deterministic barriers (database advisory lock, explicit test coordinator or equivalent).
- Record which process/session acquired each barrier and when.
- Do not rely solely on `sleep` to create the desired interleaving.
- Apply a bounded timeout to every barrier to prevent a hung CI job.
- On failure, capture sanitized SQLSTATE and test ID, not secrets/capabilities.
- Assert final database state from an independent observer connection after both participants finish.

## 12. Retry classification and failure transitions

The worker must not retry every failure indiscriminately.

Tests must cover:
- Retryable provider/network transient failure.
- Non-retryable validation/schema failure.
- Authentication/authorization failure.
- Rate limit with bounded retry delay.
- Source unavailable/inaccessible outcome.
- Browser assertion failure.
- Browser timeout.
- Unknown error classification.
- Process interruption with lease expiry.
- Human-review-required condition.

For each case assert:
- Correct stage/run terminal or non-terminal state.
- Correct safe error classification and retryability.
- No raw exception, credential, response body or internal network detail in public error fields.
- Correct retry schedule/attempt number when a retry is allowed.
- No automatic retry for unknown/non-repeatable external side effects.
- API 10 eligibility follows the frozen mapping; missing retryable classification is not treated as retryable.
- Event append and state transition are atomic.
- A retry creates a new stage attempt or new run as required; it never mutates prior attempt history.

Do not invent new stable public error codes or change the shared error registry while implementing these tests.

## 13. CI execution plan and evidence artifacts

### 13.1 Proposed job groups

Extend the existing PostgreSQL 17 workflow in controlled increments. Do not replace the working disposable-database baseline.

| Job group | Contents | Required environment |
|---|---|---|
| CI-DB-1 | Bootstrap, migrations 003–006, schema/security assertions, rollback and baseline verification | Disposable PostgreSQL 17 |
| CI-DB-2 | API 1/9/10 database transaction and state-transition smoke | Disposable PostgreSQL 17 |
| CI-DB-3 | Event/domain atomicity and guide publication invariants | Disposable PostgreSQL 17 |
| CI-WK-1 | Worker claim, lease renewal, fencing and stale-worker tests | Disposable PostgreSQL 17 + worker test harness |
| CI-WK-2 | Nine-stage orchestration using deterministic provider adapters | Disposable PostgreSQL 17 + mocked adapters |
| CI-REC-1 | Process crash/restart and transaction fault-injection matrix | Disposable PostgreSQL 17 + separate worker processes |
| CI-CON-1 | Deterministic concurrency barriers and multi-session races | Disposable PostgreSQL 17 |
| CI-SEC-DB | Role/RLS/grant adversarial matrix | Disposable PostgreSQL 17 |
| CI-ART-1 | Artifact resolver, bytes/hash, freshness and compatibility tests | Isolated filesystem/object adapter + PostgreSQL |
| CI-REPORT | Aggregate test IDs, commit SHA, workflow/job IDs, sanitized logs and cleanup outcomes | CI artifact upload |

A.5.5/A.5.6 may add dedicated network/browser/E2E workflows; do not enable live external services in these jobs by default.

### 13.2 Evidence requirements

Every test result must record:
- Stable test ID.
- Source contract and section.
- Git commit SHA and workflow run/job ID.
- PostgreSQL major/minor version.
- Runtime role used.
- Fixture aliases and generated IDs (no secret material).
- Worker identity label (never lease capability).
- Run ID, stage-run ID and event sequence where applicable.
- Expected and actual result.
- Final persisted state assertion.
- Cleanup success/failure.
- Sanitized diagnostic evidence.

The test report must distinguish:
- Database function passed.
- API HTTP route passed.
- Worker application passed.
- Browser integration passed.
- End-to-end journey passed.
- Railway staging passed.

Do not aggregate these into one ambiguous “pipeline passed” status.

## 14. A.5.4 exit criteria

- [ ] PostgreSQL 17 migration ordering, inventory and rollback validation specified.
- [ ] All nine tables, five callable functions, roles, RLS, policies, grants, triggers, indexes and key constraints covered.
- [ ] API/worker/function-owner boundaries have positive and negative tests.
- [ ] Run/stage/domain/event/guide ownership and referential integrity are covered.
- [ ] Append-only and immutable record behaviour is covered.
- [ ] Multi-record transaction atomicity and rollback failure points are specified.
- [ ] Claim, lease renewal, lease expiry, generation rotation and stale-worker fencing are covered.
- [ ] All nine stage names and approved dependency graph have lifecycle tests.
- [ ] Latest-attempt selection and immutable attempt history are covered.
- [ ] Event sequence, idempotency, causal parent and domain-write consistency are covered.
- [ ] Review pause, API 9 completion/dismissal and claim-path continuation are covered.
- [ ] API 10 resume/retry eligibility, fingerprint compatibility and no cross-run reuse are covered.
- [ ] Artifact/freshness/browser repeatability checks are represented without claiming current DB enforcement.
- [ ] Process crash/restart and publication reconciliation cases are covered.
- [ ] Concurrency matrix uses deterministic barriers rather than sleep-only orchestration.
- [ ] Existing test evidence is distinguished from missing FastAPI/worker runtime implementation.
- [ ] No event payload schema is invented for incomplete event types.
- [ ] No architecture count, public contract, database schema or shared Supabase state is changed by this plan.

## 15. Handoff to A.5.5

Next deliverable: **A.5.5 — Security, Browser Egress and Artifact/Data Integrity Validation Plan**.

It will consolidate:
- API 1 URL/SSRF and DNS/redirect controls.
- Browser-wide egress and subresource/pop-up/download restrictions.
- Playwright isolation and side-effect classification.
- API 5 event-history public redaction and secret leakage checks.
- Artifact descriptor/resolver/content-hash integrity.
- API 10 freshness and compatibility adversarial cases.
- Logging, telemetry and health/readiness non-disclosure.

A.5.5 must continue to use synthetic domains, deterministic provider adapters, isolated browser contexts and disposable PostgreSQL. Shared Supabase, live OAuth authorization, production credentials and deployment remain out of scope without separate explicit authorization.

**Implementation boundary:** this document adds no fixture code, FastAPI/worker code, migration, schema object, event type, stage, endpoint, merge or deployment. It is a reviewable validation specification only.
