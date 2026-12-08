# OAuth Assignment — Composio

Private repository for the OAuth Assignment implementation and validation work.

## Current implementation status

**Phase 3 connects the five specialised OAuth investigation agents to the existing nine-stage pipeline. The consolidated synthetic PostgreSQL 17 validation has passed on the current branch; the latest corrective changes are undergoing a fresh CI run.**

- FastAPI API operations 1–11 are present in the application.
- The worker uses the dedicated `oauth_worker` database role, PostgreSQL queue claiming, lease renewal, lease fencing and graceful shutdown.
- The canonical orchestrator registers all nine stages when the approved Evidence Extractor and Guide Composer clients are injected. Application Resolver, Documentation Discovery and Test Planner agents provide validated advisory proposals; they cannot override deterministic identity, source-trust, test-safety or publication policies.
- The worker entry point can run the actual PostgreSQL queue consumer. Investigation execution remains fail-closed unless `WORKER_ENABLE_INVESTIGATION_PIPELINE=1` is explicitly configured. `WORKER_SMOKE_MODE=1` continues to select the non-investigating idle smoke runtime.
- After the ordered stages finish, the orchestrator appends the appropriate existing investigation lifecycle event through `private.oauth_append_event`. Application Resolution's existing human-review path is not duplicated. No table, database function, API operation, event type or event-envelope field is added.
- The consolidated PostgreSQL E2E test exercises the real queue consumer and all nine canonical stage handlers using synthetic database records, a verified synthetic OAuth-flow claim and controlled test doubles for external dependencies (including the browser executor). It asserts stage outputs/statuses/events, run terminal status, a completed synthetic browser check and immutable guide JSONB publication. It does not contact OpenAI, Composio or live provider sites. Specialist-agent failures are recorded as advisory limitations and do not silently authorize or block deterministic work.
- The existing guide publication path stores the complete eighteen-property guide in `oauth_guide_versions.guide_json`; the frontend must use the persisted JSON rather than reconstructing it.

The approved identity policy uses `domain:v1:<canonical_domain>`. A name, alias, submitted URL, LLM suggestion or Composio toolkit slug alone cannot establish canonical identity. Conflicting or insufficient evidence must lead to human review.

## Validation

GitHub Actions uses a disposable PostgreSQL 17 service container for migration, security, worker fencing, stage persistence and Python contract tests. These checks do not connect to shared Supabase, Railway or WeWeb.

The consolidated end-to-end test and Python regression suite are part of the PostgreSQL 17 validation workflow. A passing CI run establishes the synthetic integration path only; it does not establish live OpenAI/Composio credentials, production Supabase connectivity, Railway deployment or real provider OAuth setup. The workflow also validates migration rollback on a disposable PostgreSQL instance.

See the [PostgreSQL 17 validation workflow](.github/workflows/postgres17-validation.yml), the [Application Resolution stage contract](docs/application_resolution_stage_contract.md), the [Documentation Discovery stage contract](docs/documentation_discovery_stage_contract.md), the [Managed OAuth Lookup stage contract](docs/managed_oauth_lookup_stage_contract.md), the [Evidence Extraction stage contract](docs/evidence_extraction_stage_contract.md), and the [Test Planning stage contract](docs/test_planning_stage_contract.md).

## Repository layout

- `db/migrations/` — approved migration candidates.
- `db/rollback/` — matching rollback candidates for disposable validation.
- `tests/sql/` — disposable database bootstrap, schema assertions, runtime smoke tests and rollback assertions.
- `tests/concurrency/` — focused worker and API concurrency checks.
- `tests/` — Python contract, API, identity, worker and PostgreSQL integration tests.
- `src/oauth_investigation_api/` — FastAPI application and separate worker package.
- `docs/` — approved contracts, validation reports and implementation notes.

## Safety boundaries

- Use synthetic data in CI and local tests.
- Never commit production credentials, OAuth client secrets, access tokens, refresh tokens or personal data.
- Do not apply migrations to shared Supabase without explicit approval.
- Do not deploy to Railway, provision secrets, enable production worker execution in a hosted environment, or perform real OAuth actions without explicit approval.
- Keep the production execution flag disabled until the CI result has been reviewed and the live environment has been separately approved and configured.
