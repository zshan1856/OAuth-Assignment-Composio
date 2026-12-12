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
