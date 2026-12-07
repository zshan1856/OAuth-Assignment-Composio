# Phase 2.1C — Deterministic official identity verification

Status: implementation candidate on a draft PR stacked on Phase 2.1B. No shared database or deployment is changed.

## Objective

Implement the optional deterministic verifier consumed by the existing Application Resolution stage. It may create a `VerifiedApplicationIdentity` only after candidate discovery and bounded retrieval produce consistent official-site evidence.

The verifier does not change the approved `domain.v1` identity key, stage JSON contracts, API 9 review flow, API 10 resume flow, database schema, event contracts, or canonical-write transaction.

## Discovery is not verification

The optional OpenAI Responses API `web_search` call is used only to discover candidate HTTPS hosts. Its text, model conclusions, ranking, and search-result titles are not identity evidence.

The verifier independently fetches candidate pages using the existing pinned public HTTPS transport. It does not trust a search result or a user-submitted URL as proof.

The Responses API web-search integration is the hosted search capability already identified in the Phase 1H research plan; no separate search provider or search infrastructure is introduced.

## Deterministic acceptance requirements

A candidate is accepted only when all of these checks pass:

1. A candidate HTTPS host is returned by search discovery.
2. The candidate is not a known shared-hosting tenant domain or a general directory/social domain.
3. The candidate homepage fetch returns HTTP 200 and HTML content.
4. The homepage exposes a non-generic application name through `og:site_name`, `application-name`, or supported JSON-LD metadata.
5. When the user submitted a name, the declared application name matches it exactly after conservative normalization.
6. The homepage title corroborates the declared application name.
7. Any homepage redirect remains on the same host, except the explicitly permitted `www.` to apex redirect. Any canonical URL remains on the fetched host, except the explicitly permitted `www.` to apex canonical relationship.
8. The homepage links to a developer/API/OAuth documentation page on the same canonical domain or one of its subdomains.
9. The linked documentation page independently fetches successfully, remains on the canonical domain or its subdomain after redirects, has no conflicting canonical host, and identifies the same application.
10. A submitted URL path is reused only if it is the candidate origin homepage; a non-root path is not treated as the homepage.
11. Exactly one candidate canonical domain satisfies the checks. Zero or multiple candidates return no verified identity and the existing human-review path remains in force.

A URL submitted by the user is not itself used as a search result or as proof. If a matching candidate is found independently through search discovery, the submitted fetch may be reused only when it is the same origin; the homepage and linked documentation checks still apply.

## Evidence and persistence

The verifier returns two evidence records using the already-approved evidence shape:

- `official_website`: fetched homepage, canonical domain, retrieval timestamp and SHA-256 content hash.
- `official_developer_documentation`: homepage-linked developer/API page, canonical-domain relationship, retrieval timestamp and SHA-256 content hash.

Only those fetched pages are labelled official/verified. Search-result URLs are not copied into the identity evidence array as proof. Raw HTML is held in memory for parsing and is not persisted by this verifier.

The existing stage then performs its existing lease-fenced transaction. Canonical application creation/reuse, investigation linking, stage output and the existing `stage.completed` event remain atomic.

## Limits and conservative fallbacks

- If `OPENAI_API_KEY` is absent, search is unavailable, the provider site has no discoverable linked developer/API documentation, page metadata conflicts, the candidate uses shared hosting, or multiple domains remain plausible, the verifier returns no identity. Application Resolution continues to human review.
- The verifier establishes a consistent official-site/documentation relationship; it does not perform legal domain-registration or corporate-ownership verification.
- It does not infer OAuth configuration, scopes, approval requirements or managed OAuth support.
- No LLM-generated statement can set `source_authority`, `verification_status`, the canonical domain, or the identity key.

## Resource and security controls

- Search uses one bounded Responses API request with low search context and `store: false`.
- The OpenAI API request itself uses the existing pinned public DNS resolver, TLS validation, no environment proxy, no redirects, no cookies, and a bounded response body.
- Candidate pages use the existing `fetch_https_url` transport and one shared 60-second source-fetch budget for the stage.
- Homepage and developer-documentation redirects are checked against the canonical-domain relationship after retrieval; an unrelated redirect destination is rejected.
- Search candidates are capped; homepage candidates and linked developer pages are capped.
- No outbound request occurs inside the canonical-write database transaction.

## Configuration

Optional worker environment:

- `OPENAI_API_KEY`: server-side key; never exposed to WeWeb or persisted in the guide.
- `OPENAI_IDENTITY_SEARCH_MODEL`: defaults to `gpt-6.2-astra`.

If the key is not configured, the verifier fails closed and returns no identity.

## Validation plan

Unit tests cover search-source parsing, HTML metadata extraction, exact product-name matching, shared-host rejection, same-domain documentation links, content hashes, and ambiguous domains.

Disposable PostgreSQL integration tests exercise the complete Application Resolution stage with synthetic search and page fixtures, asserting that the verified application, investigation link, stage output and evidence metadata are persisted together.

These tests do not call the live OpenAI API or external provider websites. They do not validate shared Supabase, Railway, WeWeb, or a production worker deployment.

## Explicit boundaries

- No schema, migration, callable database function, public API, event type, event-envelope field, stage, or guide-property change.
- No new search provider, crawler, queue, worker framework, or browser dependency.
- No shared Supabase changes, Railway deployment, secret installation, worker activation, or merge.
- The worker CLI remains fail-closed and the full nine-stage orchestrator remains unregistered.
