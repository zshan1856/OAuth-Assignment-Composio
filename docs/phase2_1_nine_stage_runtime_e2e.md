# Phase 2.1 — Nine-Stage Runtime Integration & Synthetic E2E Validation

Status: implementation candidate; CI validation pending.

## Objective

Connect the existing nine stage implementations to the existing lease-fenced PostgreSQL worker runtime and prove one synthetic investigation can complete the ordered pipeline and publish its guide through the existing architecture.

This is one consolidated implementation and validation workstream. Related wiring, lifecycle handling, documentation and end-to-end testing are kept together rather than split into additional subphases.

## Scope

1. Keep the frozen stage order:
   - `application_resolution`
   - `documentation_discovery`
   - `managed_oauth_lookup`
   - `evidence_extraction`
   - `test_planning`
   - `browser_execution`
   - `guide_composition`
   - `guide_validation`
   - `guide_publication`
2. Wire the production consumer factory to register the canonical Stage 9 handler whenever the approved guide composer is injected.
3. Wire the worker executable to the actual queue consumer and existing graceful-shutdown lifecycle. Keep execution disabled by default; require `WORKER_ENABLE_INVESTIGATION_PIPELINE=1`. The separate `WORKER_SMOKE_MODE=1` remains an idle process/lease smoke path and does not execute investigation stages.
4. After all stages complete, append `investigation.completed` through the existing `private.oauth_append_event` function. Map blocked, failed and review outcomes to the existing `investigation.partial`, `investigation.failed` and `investigation.needs_review` events respectively. Application Resolution already writes its own `investigation.needs_review` event and clears the lease; the orchestrator must not write a duplicate.
5. Use the existing repository and database contracts. Do not add tables, functions, API operations, event types, event envelope fields, queue infrastructure or agent frameworks.
6. Add dependency injection only for the existing stage dependencies needed by controlled tests: documentation fetcher, Composio client, evidence extractor, browser executor and guide composer.
7. Add one disposable PostgreSQL E2E test that runs through the actual queue consumer, uses synthetic application records and controlled external-dependency doubles, executes the nine canonical stage handlers, and verifies stage status/output/event persistence, run completion and immutable Guide JSON publication.
8. Update the worker environment example and README so they describe the actual runtime path and its explicit opt-in boundary.

## Runtime lifecycle mapping

| Pipeline outcome | Existing investigation event | Database run status |
|---|---|---|
| All nine stages completed | `investigation.completed` | `completed` |
| A stage blocks progression | `investigation.partial` | `partial` |
| A stage fails or raises an unexpected exception | `investigation.failed` | `failed` |
| A stage requests human review | `investigation.needs_review` | `needs_review` |

The terminal event is appended in a short transaction using the current lease. The existing database function remains responsible for projecting the event into the run status and clearing worker/lease fields. No lease is held while a stage performs network, browser or model work.

## Synthetic E2E scenario

- Reuse a synthetic application record only when its canonical identity is supported by the fixture's verified identity evidence.
- Fetch synthetic official documentation through the Stage 2 test fetcher.
- Return a deterministic Composio toolkit response through a fake client.
- Return one synthetic verified OAuth-flow claim with an exact quotation from the synthetic official documentation. Stage 5 plans its bounded read-only documentation check; Stage 6 runs the real persistence path with a deterministic fake browser executor, without launching a live browser.
- Compose a complete Guide JSON document with a deterministic test composer.
- Run the real Stage 8 validator and Stage 9 publication implementation.
- Claim and execute the investigation through the real `WorkerQueueConsumer.run_once()` and `LeaseSupervisor`.
- Assert all nine stage rows are completed and contain their expected output contracts; each stage has started/completed events; the run is completed and its lease is cleared; and exactly one immutable guide version is stored with all eighteen root properties and backend-owned application/run/version metadata.

The test doubles are deliberately limited to external dependencies. The canonical stage handlers, worker queue consumer, lease supervisor, evidence/source/test persistence, event projection, guide validation and guide publication remain real. Stage 6's browser executor is deterministic and does not launch Chromium or make network requests.

## Out of scope

- Shared Supabase migrations or data changes.
- Railway deployment or enabling the worker in a hosted environment.
- Live OpenAI or Composio requests in the synthetic E2E test.
- Real provider account changes, OAuth credential creation or approval submission.
- Changes to the frozen schema, event contracts, table/function counts, API operation count or stage architecture.
- Phase 3 specialised-agent integration work.

## Acceptance criteria

- [ ] Production consumer factory registers all nine canonical handlers when configured with the guide composer.
- [ ] The worker executable can select the real queue consumer while remaining disabled by default.
- [ ] Completed, partial, failed and review terminal outcomes use existing event types and lease-fenced persistence.
- [ ] One synthetic investigation runs through the actual queue consumer and all nine canonical stage handlers.
- [ ] Stage status, structured outputs and lifecycle events are persisted.
- [ ] The investigation run reaches the expected terminal status and releases its lease.
- [ ] Stage 9 publishes the complete eighteen-property Guide JSON as immutable JSONB using the existing publication function.
- [ ] The existing PostgreSQL 17 workflow passes without shared Supabase or Railway access.
- [ ] README and environment examples accurately describe the implementation and safety boundary.

A successful synthetic test closes only the Phase 2 pipeline-execution exit criterion. It does not by itself close Phase 3, prove live external integrations, or prove the complete WeWeb user journey.
