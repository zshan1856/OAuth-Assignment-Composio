# Prototype go-live policy (12 Dec 2026)

Approved by the project owner so the first version can run end to end without manual unblocking.

## Stage 1: user-supplied official URL

The user submits the application name, its official website URL and an optional description (API 1).

1. Strict verification runs first (search discovery, homepage identity metadata, linked developer docs).
2. If that cannot confirm a single identity, the worker accepts the user-supplied URL when it:
   - loads over HTTPS with a 200 HTML response, and
   - stays on the same host (a `www` ↔ apex redirect is allowed), and
   - is not shared hosting or a directory host (for example `*.github.io`).
3. The identity evidence record notes that it was accepted under this policy and that ownership was not independently cross-verified. Diagnostics report `user_supplied_official_url_accepted`.

A URL supplied in an identity review answer (`none_of_these` + URL) is handled the same way, so the review no longer loops.

## Stages 7 and 8: publish with thin evidence

- Stage 7 allows material instructions with no `evidence_claim_keys` when a supplied source excerpt states them. The composer is told to record these in `limitations` as not evidence-verified. Claim keys that do not exist are still rejected.
- Stage 8 still records every finding. Evidence-gap findings (unsupported flow, redirect rule, required scope, required credential, approval requirement, conflicting claim, provider source without a validated claim) no longer block. Critical findings (for example a secret not marked sensitive) and all structural/provenance errors still block.
- Stage 9 publishes automatically after Stage 8 returns `valid` (PR #78).

No table, column, function, API operation, event type or Guide JSON property changes.

## Stage 2: documentation starting point

- When Stage 1 accepts the user-supplied URL, it also picks a documentation starting page on the same host: the most OAuth-relevant web search result (oauth, then auth/token/scope, then docs/developer/api), else a docs link from the homepage, else the homepage itself.
- If an application still has no verified documentation URL, Stage 2 starts from `https://<canonical_domain>/` and follows its same-host documentation links instead of blocking.

## Named directory hosts and reused applications

- A site the user names as official is accepted even if it is on the search-discovery directory list (github.com, linkedin.com, x.com, ...). Only tenant shared hosting (for example `*.github.io`) is refused. Docs pages on subdomains of the official host (for example `docs.github.com`) can be the documentation starting point.
- When an existing application is reused and has no `developer_url`, Stage 1 fills it from the fresh identity on the same domain and appends that documentation evidence. Existing values are never overwritten.

## Guide quality policy (12 Dec 2026, approved by Zee)

- Labelled estimates are allowed: difficulty, setup effort and approval wait are always estimated with a rubric, a `basis` (`official_documentation` or `inferred`) and a `confidence`.
- The guide JSON may gain optional, provider-neutral fields (see the schema description); existing fields keep their meaning.
- Read-only provider probes are allowed: discovery metadata fetches and opening a documented authorization endpoint with a deliberately invalid `client_id` on the provider's own domain. No sign-in, consent, `state` or `code` is ever sent.
- Longer runs and more model calls are acceptable for output quality.
- When no scenario description is given, the guide assumes a multi-tenant web app using the authorization code flow and says so once; a missing scenario is never a blocker.
- Internal pipeline diagnostics go to `metadata.pipeline_notes`, not to user-facing limitations.
