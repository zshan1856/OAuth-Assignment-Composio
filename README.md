# OAuth Assignment — Composio

Private repository for the OAuth Assignment implementation and validation work.

## Current implementation status

**Phase 3 connects the five specialised OAuth investigation agents to the existing nine-stage pipeline. PostgreSQL 17 Migration Validation passed in GitHub Actions run #578 on commit `c672af22343d9c607526bea4f9f9c3387fded1cd` (469 Python tests passed).**

- FastAPI API operations 1–11 are present in the application.
- The worker uses the dedicated `oauth_worker` database role, PostgreSQL queue claiming, lease renewal, lease fencing and graceful shutdown.
- The canonical orchestrator registers all nine stages when the approved Evidence Extractor and Guide Composer clients are injected. Application Resolver, Documentation Discovery and Test Planner agents provide validated advisory proposals; they cannot override deterministic identity, source-trust, test-safety or publication policies.
- The worker entry point can run the actual PostgreSQL queue consumer. When `WORKER_ENABLE_INVESTIGATION_PIPELINE` is not `1` and smoke mode is not selected, the process remains alive in an idle signal-wait loop without loading database settings, connecting to PostgreSQL or claiming queue jobs. `WORKER_SMOKE_MODE=1` remains a separate synthetic queue smoke mode.
- After the ordered stages finish, the orchestrator appends the appropriate existing investigation lifecycle event through `private.oauth_append_event`. Application Resolution's existing human-review path is not duplicated. No table, database function, API operation, event type or event-envelope field is added.
- The consolidated PostgreSQL E2E test exercises the real queue consumer and all nine canonical stage handlers using synthetic database records, a verified synthetic OAuth-flow claim and controlled test doubles for external dependencies (including the browser executor). It asserts stage outputs/statuses/events, run terminal status, a completed synthetic browser check and immutable guide JSONB publication. It does not contact OpenAI, Composio or live provider sites. Specialist-agent failures are recorded as advisory limitations and do not silently authorize or block deterministic work.
- The existing guide publication path stores the complete eighteen-property guide in `oauth_guide_versions.guide_json`; the frontend must use the persisted JSON rather than reconstructing it.

The approved identity policy uses `domain:v1:<canonical_domain>`. A name, alias, submitted URL, LLM suggestion or Composio toolkit slug alone cannot establish canonical identity. Conflicting or insufficient evidence must lead to human review.

## Validation

GitHub Actions uses a disposable PostgreSQL 17 service container for migration, security, worker fencing, stage persistence and Python contract tests. These checks do not connect to shared Supabase, Railway or WeWeb.

Run #578 passed the consolidated PostgreSQL 17 validation, including 469 Python tests and disposable migration rollback assertions. This establishes the synthetic integration path only; it does not establish live OpenAI/Composio credentials, production Supabase connectivity, Railway deployment or real provider OAuth setup.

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
- Do not provision secrets, enable production worker execution in a hosted environment, or perform real OAuth actions without explicit approval.
- Keep the production execution flag disabled until the CI result has been reviewed and the live environment has been separately approved and configured.

## Railway runtime configuration

The API and worker are separate Railway services backed by this repository.

### API service

- Builder: Dockerfile.
- Dockerfile path: `/Dockerfile.api`.
- The image installs the project from `pyproject.toml`, including the pinned Uvicorn dependency.
- Start command: `uvicorn oauth_investigation_api.app:app --host 0.0.0.0 --port $PORT`.
- Healthcheck path: `/api/v1/health`.
- Root directory: repository root.
- Required service variables: `DATABASE_URL` using the dedicated `oauth_api` login, and `OAUTH_CURSOR_SIGNING_KEY` (a private random secret of at least 32 bytes).
- Do not use the Supabase `postgres` owner login for the API.

### Worker service

- Builder: Dockerfile.
- Dockerfile path: `/Dockerfile.worker`.
- Root directory: repository root.
- The image installs the project and the matching Chromium browser/system dependencies at build time.
- Required service variables: `WORKER_DATABASE_URL` using the dedicated `oauth_worker` login and a stable `WORKER_ID`.
- OpenAI model/API variables are required before enabling the full investigation pipeline. `COMPOSIO_API_KEY` is optional for startup but required for successful managed OAuth directory lookup.
- The image defaults `WORKER_ENABLE_INVESTIGATION_PIPELINE=0` and `WORKER_SMOKE_MODE=0`. Keep the execution flag disabled until database access, startup, browser availability and the approved runtime checks have been validated.

Do not commit secret values. Configure them only through Railway's secret variables. A successful CI run against disposable PostgreSQL is not proof of live Railway/Supabase connectivity or provider integration.
