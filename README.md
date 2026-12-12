# OAuth Investigation Agent

Give the agent an app's name and official website. It investigates how a developer gets OAuth working with that provider, and it publishes a shareable guide that answers three questions up front:

- **How hard is it?** Difficulty, with the reasons behind it.
- **How long will it take?** A setup-effort range in hours.
- **Will someone have to approve it?** Approval or review status, and the expected wait.

The guide then covers the step-by-step setup (portal links, form fields, gotchas), the OAuth configuration (endpoints, PKCE, scopes, redirect rules, credentials, token behaviour), blockers, and what an agent can do versus what needs a human. It also separates what was verified from what remains uncertain. Every provider fact cites a verbatim quote from official documentation. Estimates are labelled with their basis and confidence.

- **Live app:** https://oauth-agent-production.weweb.io/ (WeWeb front end)
- **API:** `https://oauth-assignment-api-production.up.railway.app/api/v1/health`

## How it works

```
WeWeb ──► FastAPI (API 1–11) ──► Postgres queue (Supabase) ──► Worker (Railway)
                                                                │
  1 Application resolution     official identity from the user's name + URL
  2 Documentation discovery    crawl + targeted official-docs search + OIDC metadata
  3 Managed OAuth lookup       Composio toolkit directory (managed auth available?)
  4 Evidence extraction        LLM extracts atomic claims, each with a verbatim quote
  5 Test planning              compact, safety-classified checks (agent vs human)
  6 Browser execution          Playwright: re-verify quotes live, probe authorize endpoint
  7 Guide composition          LLM writes the guide + usefulness gate with one repair pass
  8 Guide validation           deterministic provenance, citation and safety checks
  9 Guide publication          immutable, versioned guide JSON (auto-published)
```

Five specialist agents run inside the stages:

| Agent | Stage | What it does |
|---|---|---|
| Application Resolver | 1 | Reviews candidate records and explains the identity choice. The user's official URL is trusted. |
| Documentation Discovery | 2 | Rates each page's relevance and names coverage gaps. Its research questions trigger a second search round, and pages it rates not relevant are dropped. |
| Evidence Extractor | 4 | Extracts atomic claims, each with an exact quote, a plain-English summary, the exact value, and the app type it applies to. |
| Test Planner | 5 | Proposes provider-specific checks. Its proposals become human checks (for example, "compare redirect URIs including the port"). |
| Guide Composer | 7 | Writes the developer-facing guide following an estimation rubric. A usefulness gate requests one repair when the guide is vague. |

Progress for a live view is available from API 4 (latest run and stage progress) and API 5 (event stream).

## Key decisions

- **Evidence first, estimates labelled.** Provider facts must come from official documentation and carry a verbatim quote, and Stage 8 rejects fabricated citations. Difficulty, effort and approval wait are rarely stated in documentation, so the composer estimates them with an explicit rubric and marks each one `official_documentation` or `inferred`, with a confidence level.
- **Trust the user's official URL.** Stage 1 accepts the submitted homepage (HTTPS, same host, no shared hosting) instead of looping on strict homepage heuristics.
- **Default scenario.** When no description is given, the guide assumes a multi-tenant web app using the authorization code flow, and says so once.
- **Auto-publish with thin evidence.** Once the identity is confirmed, gaps in the evidence are reported in the guide and do not block publication. Structural, provenance and safety violations still block.
- **Read-only verification only.** The agent never signs in, creates apps or secrets, or grants consent. Its checks re-read official pages and open the documented authorize endpoint with a deliberately invalid `client_id`. Anything account-specific is a human check.
- **Composio context.** When Composio offers managed OAuth for the provider, the guide recommends that route: no provider app and no provider review for the developer. It still documents the self-built path.
- **Deterministic readiness score.** A 0–100 score built from official evidence, topic coverage, checks that passed, and whether a managed route exists. It is rebuilt and verified in Stage 8.

## Guide format

The guide is JSON (`src/oauth_investigation_api/schemas/oauth-guide-1.0.schema.json`) with 18 root sections. The developer-facing fields added in December are optional, so guides published earlier stay valid:

- `overview.tldr`, `overview.recommended_path` and `overview.common_pitfalls`
- `confidence` on each estimate
- `oauth_configuration.app_types`, `endpoints`, `pkce` and `token_behavior`
- `setup_steps[].form_fields`
- `evidence_summary[].plain_summary`
- `scenario.assumed`
- `metadata.pipeline_notes`

## Evaluating quality

`scripts/golden_set.py` submits a deliberately varied set of providers and scores each published guide:

| App | Why it's in the set |
|---|---|
| GitHub | Two app types (OAuth app vs GitHub App); self-serve |
| Google | Consent screen; verification for sensitive scopes |
| Slack | Bot vs user scopes; Marketplace review only for distribution |
| Notion | Public integrations; user-selected page access |
| HubSpot | Developer-account apps; optional Marketplace listing |
| Zoom | Marketplace app review before other accounts can install |
| Hugging Face | Smaller provider; OpenID scopes and PKCE |
| Linear (live demo) | An app the agent has not seen before |

Each guide gets two scores. **Usefulness** is the share of 14 checks it passes, such as a TL;DR, estimates, at least three actionable steps, endpoints, credentials and pitfalls. **Fact recall** is a hand-written checklist of facts a correct guide must mention.

```bash
export OAUTH_API_BASE=https://oauth-assignment-api-production.up.railway.app
export OAUTH_WORKSPACE_TOKEN=...   # your workspace capability token; never commit it
python scripts/golden_set.py submit
python scripts/golden_set.py evaluate
```

Baseline before the quality work (guides published 12 Dec, 10:13–10:15 UTC):

| App | Usefulness | Fact recall | Difficulty | Effort | Approval |
|---|---|---|---|---|---|
| GitHub | 7 | 75 | unknown | none | unknown |
| Hugging Face | 43 | 100 | unknown | none | unknown |

## Limitations

- Estimates for effort and approval wait are inferred unless the provider documents them. Treat low-confidence values as a starting point.
- Documentation discovery is limited to the provider's own domain and its subdomains. Docs hosted on another domain are found only through links or search results on that domain.
- Verification is read-only. The agent cannot prove that a real app's configuration works, and it cannot see account-specific review status.
- The agent never performs a real OAuth consent or token exchange.
- A run takes about 2 to 4 minutes, and LLM output can vary between runs. The fact-recall checklist is a reviewer aid, not ground truth.
- Supabase Broadcast is not implemented. The live view polls APIs 4 and 5.

## Running it

### Local development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
pytest -q            # Postgres and Playwright tests are skipped locally and run in CI
```

The full CI (`.github/workflows/postgres17-validation.yml`) applies the migrations to a disposable PostgreSQL 17 instance. It then runs the SQL smoke tests, the concurrency checks, and the whole Python suite, including the Playwright tests.

### Railway

The API and the worker are separate Railway services built from this repository. Both auto-deploy from `main`.

**API service** (`Dockerfile.api`)
- Start command: `uvicorn oauth_investigation_api.app:app --host 0.0.0.0 --port $PORT`.
- Healthcheck: `/api/v1/health`.
- Variables: `DATABASE_URL` (the dedicated `oauth_api` login, never the Supabase owner) and `OAUTH_CURSOR_SIGNING_KEY` (at least 32 random bytes).

**Worker service** (`Dockerfile.worker`, which includes Chromium)
- Variables: `WORKER_DATABASE_URL` (the `oauth_worker` login), `WORKER_ID`, `WORKER_ENABLE_INVESTIGATION_PIPELINE=1`, `OPENAI_API_KEY`, `OPENAI_GUIDE_MODEL`, `OPENAI_SPECIALIZED_AGENT_MODEL`, optional `OPENAI_EVIDENCE_EXTRACTION_MODEL` and `OPENAI_IDENTITY_SEARCH_MODEL`, and `COMPOSIO_API_KEY`.
- Hosted documentation search reuses `OPENAI_API_KEY`.

Configure secrets only as Railway variables. Never commit them.

## Repository layout

- `src/oauth_investigation_api/`: the FastAPI app (`api*_router.py`) and the worker (`worker/`, one module per stage).
- `db/migrations/`, `db/rollback/`: migrations and their rollbacks.
- `docs/`: stage contracts, the go-live policy (`docs/prototype_go_live_policy.md`) and design notes.
- `scripts/golden_set.py`: the quality evaluation.
- `tests/`: unit, contract, Postgres, Playwright, SQL and concurrency tests.
