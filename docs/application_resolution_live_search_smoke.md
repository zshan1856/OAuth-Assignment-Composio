# Phase 2.1D — Live identity-search adapter and Stage 1 wiring

Status: implementation candidate on a draft PR targeting current main. Automated CI passed on Run #661. No live API credential has been exercised; no shared database or deployment is changed.

## Objective

Turn the Phase 2.1C official-identity verifier into an explicitly configured part of the existing Application Resolution stage and provide a safe, operator-run smoke command for the real OpenAI Responses API web-search adapter.

This remains a Stage 1 task. It does not implement or activate the nine-stage worker pipeline.

## Stage 1 wiring

- The production worker creates `OfficialIdentityVerifier` from environment and injects it into the existing orchestrator/Stage 1 builder.
- If `OPENAI_API_KEY` is absent, the factory returns no verifier and Stage 1 retains its existing human-review fallback.
- Tests and custom callers can inject a verifier explicitly; passing `identity_verifier=None` disables external identity discovery.
- If the API key is absent, Stage 1 retains the existing human-review fallback for unsupported new identities.
- Search/API errors are fail-closed by the verifier and cannot establish identity.

## Live smoke command

After installing the project in a local environment, configure the key as an environment variable and run:

```powershell
$env:OPENAI_API_KEY = "<your key>"
$env:OPENAI_IDENTITY_SEARCH_MODEL = "gpt-6-luna"
oauth-identity-verification-smoke "Slack"
```

On macOS/Linux:

```bash
export OPENAI_API_KEY="<your key>"
export OPENAI_IDENTITY_SEARCH_MODEL="gpt-6-luna"
oauth-identity-verification-smoke "Slack"
```

The command:
1. Makes exactly one live Responses API web-search request.
2. Parses the returned source URLs.
3. Reuses those sources for the existing deterministic homepage and linked developer-documentation checks (no second search request).
4. Prints sanitized candidate-level fetch outcomes, precise homepage rejection reason codes, developer-link counts, and verified identity or human-review fallback.
5. Exits without connecting to PostgreSQL, claiming a queue item, or writing any database row.

Do not pass the API key as a command-line argument or commit it to the repository. Do not add it to WeWeb. For this local smoke test, use a temporary environment variable and remove it from the shell when finished.

## Failure visibility

The adapter now raises a sanitized `OpenAIWebSearchError` for non-200 HTTP responses, network/timeouts, oversized responses, malformed JSON and unexpected Responses payload shape. It does not log request headers, API keys or response bodies. The Application Resolution stage catches verifier failures at its trust boundary and continues to the existing review path.

## Sanitized homepage diagnostics

The smoke command reports a bounded reason code for the first failed homepage check: HTTP 429/403/5xx and other HTTP/content-type failures; missing, conflicting, generic or mismatched brand metadata; missing or mismatched page title; invalid canonical URL or host mismatch; disallowed homepage redirect; missing developer links; or developer-link destinations rejected by the existing URL policy.

For pages that pass identity checks, diagnostics include only recognized and eligible developer-link counts. They never emit raw titles, brand metadata, anchor text, page paths, query strings, response bodies, headers or exception messages. Rate limits are reported as availability outcomes; the command does not retry automatically or relax identity checks.

A cross-host documentation redirect is reported as verified only when its final host matches the documentation destination of the identity that actually passed all checks. Another candidate's successful identity cannot make an unrelated redirect appear verified.

## Validation

Automated tests use synthetic search results and HTML fixtures. They validate:
- Stage auto-wiring only when the environment key exists.
- Explicit verifier injection and explicit disablement.
- One-search reuse in the smoke command.
- Verified identity, no-result and no-verification outcomes.
- No database writes and no queue claims from the smoke command.

The live API request must be run by an operator with a valid key. GitHub Actions does not use a live credential and cannot claim that this live test passed.

### Developer-documentation verification

A fetched application homepage must explicitly link to a candidate developer/documentation destination. Search results alone cannot authorize an external documentation host. The verifier fetches that destination over pinned public HTTPS and requires both:
- Application identity signals matching the canonical application.
- Documentation context plus technical content (for example OAuth/authentication, API endpoints, scopes, tokens, SDKs, requests or webhooks).

A linked developer hub may be followed for one additional bounded hop to its linked technical documentation. The hub itself is not recorded as documentation evidence. Same-host redirects remain supported. A cross-host documentation migration is accepted only when the fetched destination independently matches the application identity, declares a canonical URL on its own final host, and links back to the already verified application domain using an application-name label. The pinned HTTPS fetcher validates every redirect hop and public destination; shared-hosting and directory hosts remain excluded.

This reciprocal check is deliberately contextual: it does not create a global redirect allowlist or trust a destination merely because it appeared in search results. A cross-host destination without the matching identity, canonical-host, and reciprocal-link evidence must fail verification and fall back to human review. Feature/marketing pages without technical documentation content must also fail verification.

## Explicit boundaries

- No schema, migration, database function, public API, event type, event field, stage or guide JSON contract changes.
- No OpenAI SDK or new search provider dependency.
- No live API call in CI.
- Precise homepage diagnostics for rate limits, brand mismatch/conflicts and missing developer links.
- Sanitized diagnostic output without fetched page content or sensitive URL components.
- No shared Supabase, Railway, WeWeb or production secret changes.
- No production worker activation or deployment: the worker remains idle unless `WORKER_ENABLE_INVESTIGATION_PIPELINE=1` is explicitly set. This PR does not change that default.
- No merge.
