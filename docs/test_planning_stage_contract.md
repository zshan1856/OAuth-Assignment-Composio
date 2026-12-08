# Test Planning Stage Contract

Status: **Phase 2.5 implementation candidate**. This contract implements the existing `test_planning` stage. It does not change the governing roadmap, database schema, public API, event catalogue, event envelope or published guide contract.

## 1. Responsibility

The stage consumes the latest persisted `evidence_extraction.output.v1` for the current run and produces a structured plan for Stage 6 Browser Execution and human follow-up.

It:

1. Verifies the Stage 4 output belongs to the same resolved application and run.
2. Reconciles every proposed claim with its persisted `oauth_evidence_claims` row.
3. Verifies each cited source belongs to the same investigation/run and remains an official, retrieved source.
4. Creates read-only browser verification plans for verified claims.
5. Creates human-only, read-only provider-console review plans for configuration-sensitive claims.
6. Creates evidence-reconciliation plans for inferred, unverified or conflicting claims.
7. Creates explicit follow-up plans for coverage categories Stage 4 could not establish.
8. Records prohibited actions and the reason they must not be attempted in the prototype.
9. Persists planned test rows in the existing `oauth_test_runs` table and the versioned stage output in `oauth_investigation_stage_runs.output_json`.

It does not browse, execute tests, authenticate to provider accounts, change settings, create credentials, submit registrations, initiate OAuth consent, or claim that any test has passed.

## 2. Planning policy

This stage uses a deterministic policy-driven planner rather than an LLM. The input is already structured and source-validated by Stage 4. The remaining decisions are safety classifications and fixed task templates; using a model here would add no necessary capability and could introduce unsafe or unsupported actions.

### Agent-executable

Only read-only inspection of public official documentation is agent-executable. Stage 6 may open the cited public page and verify that the relevant text remains visible. It must not submit forms, sign in, or modify state.

### Human-executable

A human may:
- Inspect their own provider console in read-only mode.
- Review cited evidence and resolve uncertainty.
- Perform manual follow-up when a requirement is missing from the available excerpts.

Private account access always remains human-controlled. A plan requiring credentials does not authorize the agent to collect or use them.

### Approval requirements

The plan records whether:
- User approval is required before a human review.
- Provider approval is a prerequisite identified by the evidence.

These are planning flags only. They do not grant approval or imply that approval has been obtained.

### Prohibited actions

The prototype must not:
- Create, retrieve, expose or rotate real provider OAuth credentials.
- View, copy or record a provider client-secret value. A human may verify that credentials are configured without revealing the secret value.
- Submit or modify an external OAuth application registration.
- Grant scopes, change permissions or modify provider account settings.
- Complete real OAuth consent or authorize a real user connection.

Private provider-dashboard inspection is human-only. No private dashboard access is performed by the agent.

## 3. Input and trust boundaries

The stage reads only the latest `evidence_extraction.output.v1` from the same run. It verifies application identity, contract version and extraction status.

Each claim must have a persisted `oauth_evidence_claims` row linked to the exact Stage 4 run. Claim key, text, evidence level, confidence, verification state, metadata classification and source references must match the database row.

Each source reference is checked against `oauth_guide_sources` for the same investigation/run, with matching URL and content hash, `source_authority='official'`, `retrieval_status='retrieved'`, and a `stage_run_id` belonging to `documentation_discovery`. The source must also appear in the Stage 4 output source list. Invalid claims are excluded and counted in the stage limitations rather than planned as confirmed requirements.

A missing coverage category is not a negative fact. It creates a human follow-up marked `not_verifiable` until an authoritative source or human-confirmed instruction is available.

## 4. Persistence

No schema change is required.

Each planned item is inserted into the existing `oauth_test_runs` table with:
- `status='planned'`
- `test_plan` containing the complete structured plan item
- `execution_result='{}'`
- `assertions='[]'`
- `artifacts='[]'`
- `browser_metadata='{}'`

The stage output is stored in `oauth_investigation_stage_runs.output_json` using contract version `test_planning.output.v1`. It includes the application, Stage 4 reference, planned tests with their persisted test IDs, per-category coverage, safety boundaries, limitations, summary counts and planner policy metadata.

The existing `oauth_test_runs` grants and worker RLS policy provide the required persistence path. Stage 5 does not alter test rows after insertion and does not set execution results.

## 5. Events and transaction boundaries

The stage reuses `stage.started`, `stage.completed` and `stage.blocked`. It does not emit `test.started`, `test.completed`, `test.failed` or `test.skipped` because no test has been executed.

Creation of planned test rows, stage output and the terminal stage event occurs in one short lease-fenced database transaction. No network or browser work occurs in this stage.

If Stage 4 output is missing, malformed or belongs to a different application, Stage 5 persists a blocked result with no planned tests. If individual claims fail deterministic reconciliation, those claims are excluded and the limitation is disclosed.

## 6. Output contract

Contract version: `test_planning.output.v1`.

Root properties:
- `contract_version`
- `planning_status`: completed, partial or blocked
- `application`
- `evidence_extraction`: Stage 4 stage-run ID, contract version and validated claim count
- `tests`: planned tests with persisted `test_run_id`, `test_type`, `test_name` and structured `plan`
- `coverage`: each of the eight Stage 4 categories, evidence status, claim IDs and planned test IDs
- `safety_boundaries`
- `limitations`
- `summary`: planned, agent, human, credential, provider-approval and not-verifiable counts
- `planning_policy`

`planning_status='completed'` means the plan was successfully generated and persisted, even when some planned actions are human-only or not verifiable by the prototype. `partial` means the planner had to exclude claims or cap the number of plans, or had no validated claims to plan from. Neither status means tests were executed or passed. Execution results are exclusively Stage 6's responsibility.

## 7. Non-goals

- No new table, column, function, API operation, event type, event-envelope field, dependency, service or infrastructure.
- No Stage 6 browser execution.
- No provider-side configuration changes or real OAuth actions.
- No production deployment or worker activation.
- No integration into the complete worker orchestration in this phase.
