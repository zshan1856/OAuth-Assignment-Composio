# OAuth Assignment — Composio

Private repository for the OAuth Assignment implementation and validation work.

## Current implementation status

**The API and lease-fenced worker foundations are integrated. The nine-stage investigation pipeline is not yet production-ready.**

- FastAPI API operations 1–11 are present in the application.
- The worker has a dedicated database role, queue-claim and lease-renewal primitives, lease supervision, and fenced database transactions.
- The deterministic Application Resolution stage is implemented with versioned stage JSON, persisted lifecycle events, canonical identity linking, and the existing blocking human-review path.
- Documentation Discovery is implemented as a bounded Stage 2 handler. It starts from the verified developer documentation URL, stays on that hostname across redirects and discovered links, and persists source metadata and excerpts.
- Managed OAuth Lookup is implemented as Stage 3. It requires exact application-name and verified-domain matching before accepting a Composio toolkit match, and it stores only allowlisted managed-auth metadata.
- Evidence Extraction is implemented as Stage 4. It sends only bounded, retrieved official documentation excerpts to OpenAI Structured Outputs, validates source ownership and exact quotations deterministically, and persists accepted claims and evidence events through the existing schema.
- The investigation orchestrator registers Stages 1–5 and preserves the agreed nine-stage order. Stage 5 reconciles Stage 4 claims against persisted evidence and creates bounded read-only agent checks, human-only follow-ups and explicit prohibited-action boundaries. It persists planned tests without executing them.
- A partial extraction or partial test plan is a completed stage with explicit coverage limitations; blocked prerequisites halt progression. The orchestrator refuses to execute a run until all nine stage handlers are registered. Stages 6–9 are not yet implemented as production handlers.
- The production worker entry point remains disabled. Only the explicitly selected synthetic smoke mode can run.

The approved identity policy uses `domain:v1:<canonical_domain>`. A name, alias, submitted URL, LLM suggestion or Composio toolkit slug alone cannot establish canonical identity. Conflicting or insufficient evidence must lead to human review.

## Validation

GitHub Actions uses a disposable PostgreSQL 17 service container for migration, security, worker fencing, stage persistence and Python contract tests. These checks do not connect to shared Supabase, Railway or WeWeb.

See the [PostgreSQL 17 validation workflow](.github/workflows/postgres17-validation.yml), the [Application Resolution stage contract](docs/application_resolution_stage_contract.md), the [Documentation Discovery stage contract](docs/documentation_discovery_stage_contract.md), the [Managed OAuth Lookup stage contract](docs/managed_oauth_lookup_stage_contract.md), and the [Evidence Extraction stage contract](docs/evidence_extraction_stage_contract.md), and the [Test Planning stage contract](docs/test_planning_stage_contract.md).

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
- Do not deploy to Railway, provision secrets, enable production worker execution, or perform real OAuth actions without explicit approval.
- Keep the production worker fail-closed until all nine stage handlers and their essential stop/review/failure behavior are implemented and validated.
