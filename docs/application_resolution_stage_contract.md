# Application Resolution Stage Contract

Status: **Approved by the user on 2026-12-07.** This document freezes the Application Resolution stage's identity policy, deterministic outcomes, versioned JSON contracts, evidence requirements, human-review path and transactional persistence boundary. It is subordinate to the governing roadmap and frozen architecture. It does not authorize schema, function, endpoint, event, stage, event-envelope or guide-property changes.

## 1. Purpose

The existing `application_resolution` stage establishes which canonical application the user intended and links that canonical record to the investigation. API 1 only records the submitted input and creates the investigation/run. API 1 must continue to return `application_id: null` in its immutable creation response.

The resolver must not confuse a familiar product name, an LLM suggestion, a Composio toolkit slug or a normalized display name with proof of canonical identity.

## 2. Frozen identity key

The primary identity key is:

```text
domain:v1:<canonical_domain>
```

The value is a verified official canonical hostname, not a URL, path, display name, toolkit slug or guessed domain.

### Canonical hostname rules

1. Parse and validate the hostname using the existing approved URL/SSRF policy.
2. Convert internationalized hostnames to their ASCII IDNA form and lowercase the result.
3. Remove a trailing DNS root dot.
4. Remove a leading `www.` only when a verified redirect or canonical relationship proves that it is an alias of the non-`www` hostname.
5. Do not automatically collapse arbitrary subdomains. For example, `api.example.com` and `example.com` remain distinct unless official evidence explicitly establishes the canonical relationship.
6. Do not use shared-hosting, marketplace, app-store, URL-shortener or generic SaaS tenant domains as the provider's identity.
7. A submitted domain is a candidate, not proof. It becomes canonical only after official ownership/relationship evidence is independently verified.

The key version `domain.v1` permits a future policy evolution without silently changing the meaning of existing keys. Such evolution would require a separately reviewed migration/reconciliation plan; this contract does not define one.

### Non-key fields

- `normalized_name` is a search/display lookup aid and is not unique identity proof.
- `composio_toolkit_slug` is supporting integration metadata and is not a primary identity key.
- Aliases and application variants are discovery aids. They cannot independently establish identity.
- Distinct products owned by the same company must not be merged solely because they share a corporate domain. If the official product identity cannot be distinguished, request human review.

## 3. Evidence precedence and trust

Evidence is evaluated in this order:

1. Verified official application website establishing the product and its domain.
2. Official developer documentation linked from the verified official website.
3. Official corporate, product or legal pages establishing ownership and product/domain relationships.
4. An existing canonical application row whose stored identity evidence independently matches the newly verified identity.
5. A verified Composio toolkit-to-application mapping as supporting evidence only.
6. Existing aliases and normalized names for candidate discovery only.
7. LLM-generated suggestions as hypotheses only.

The lower-ranked evidence cannot override contradictory higher-ranked evidence. A Composio toolkit slug, an LLM answer, a search result snippet, a user-supplied name or a user-supplied URL alone is not proof.

Every evidence item must distinguish the source's authority from the verification outcome. A source can be official but still fail to prove the specific product/domain relationship.

### Evidence record shape

Each `identity_evidence` entry in stage output uses this JSON shape:

```json
{
  "evidence_id": "stable-stage-local-id",
  "evidence_type": "official_website",
  "source_url": "https://example.com/",
  "source_title": "Example",
  "source_authority": "official",
  "verification_status": "verified",
  "supports": "canonical_domain",
  "observed_value": "example.com",
  "relationship": "official_product_domain",
  "retrieved_at": "2026-12-07T10:00:00Z",
  "content_hash": "sha256-hex-or-null",
  "notes": "The official site identifies the product and canonical host."
}
```

Allowed `evidence_type` values: `official_website`, `official_developer_documentation`, `official_corporate_or_legal_page`, `verified_existing_record`, `composio_toolkit_mapping`, `alias_candidate`, `llm_hypothesis`, `user_supplied_input`.

Allowed `source_authority` values mirror the existing source contract: `official`, `third_party`, `community`, `unknown`.

Allowed `verification_status` values: `verified`, `not_verified`, `conflicting`, `inaccessible`, `not_applicable`.

Allowed `supports` values: `application_identity`, `canonical_domain`, `developer_portal`, `product_variant`, `toolkit_mapping`, `candidate_discovery_only`.

Evidence IDs are local references within the stage output, not new database identifiers or a new persisted table. Where a retrieved source is persisted, use the existing `oauth_guide_sources` row and its existing `stage_run_id`; the stage output may refer to that row using an existing artifact/source reference convention only after that convention is confirmed in implementation. Do not add columns or invent an artifact storage contract.

## 4. Resolution outcomes

Only two terminal outcomes are defined for this stage:

- `resolved`: identity is established by sufficient non-conflicting evidence, and the canonical application has been created or reused and linked.
- `needs_review`: identity is ambiguous, insufficiently supported, or materially conflicting. No canonical application is created from the unresolved candidate, and `oauth_investigations.application_id` remains null.

A resolved stage may use these methods: `verified_domain_match`, `verified_domain_new_application`, `human_confirmed_verified_domain`.

A review stage may use these reasons: `ambiguous_application`, `insufficient_identity_evidence`, `conflicting_identity_evidence`, `unverified_submitted_domain`.

A unique-key conflict is not itself proof of identity. Reload the existing row and verify its stored identity evidence. If consistent, reuse it. If inconsistent or unverifiable, stop and use human review. Never silently overwrite conflicting canonical values.

## 5. Versioned stage JSON contracts

The stage input and output are stored in the existing `oauth_investigation_stage_runs.input_json` and `output_json` JSONB fields. Both root values must be JSON objects.

### Input — `application_resolution.input.v1`

```json
{
  "contract_version": "application_resolution.input.v1",
  "submitted_input": "Slack",
  "submitted_url": null,
  "scenario_input": {},
  "candidate_applications": [],
  "identity_policy_version": "domain.v1"
}
```

Field rules:

- `contract_version` is exactly `application_resolution.input.v1`.
- `submitted_input` is the exact original user-submitted value, not a normalized rewrite.
- `submitted_url` is the already parsed/normalized HTTPS URL when the user explicitly supplied a valid URL; otherwise JSON null.
- `scenario_input` is the existing investigation scenario object.
- `candidate_applications` is a list of existing canonical records discovered as candidates. Each entry may include only existing record identifiers and the candidate fields needed for comparison; it is not identity proof.
- `identity_policy_version` is exactly `domain.v1`.

### Output — `application_resolution.output.v1`

Resolved example:

```json
{
  "contract_version": "application_resolution.output.v1",
  "resolution_status": "resolved",
  "resolution_method": "verified_domain_match",
  "application_id": "00000000-0000-0000-0000-000000000000",
  "identity_key": "domain:v1:slack.com",
  "canonical_application": {
    "canonical_name": "Slack",
    "normalized_name": "slack",
    "canonical_domain": "slack.com",
    "website_url": "https://slack.com/",
    "developer_url": null,
    "composio_toolkit_slug": null,
    "aliases": [],
    "application_variants": []
  },
  "identity_evidence": [],
  "resolution_reason": "existing_application_reused",
  "review_id": null
}
```

Review example:

```json
{
  "contract_version": "application_resolution.output.v1",
  "resolution_status": "needs_review",
  "resolution_method": null,
  "application_id": null,
  "identity_key": null,
  "canonical_application": null,
  "identity_evidence": [],
  "resolution_reason": "ambiguous_application",
  "review_id": "00000000-0000-0000-0000-000000000000"
}
```

Output rules:

- `contract_version` is exactly `application_resolution.output.v1`.
- For `resolved`, `application_id`, `identity_key` and `canonical_application` are non-null; `review_id` is null.
- For `needs_review`, `application_id`, `identity_key` and `canonical_application` are null; `review_id` identifies the existing persisted review.
- `canonical_application` contains only the fields shown above. `application_variants` and `aliases` are JSON arrays; `developer_url` and toolkit slug may be null.
- `identity_evidence` is an array using the evidence record shape in section 3.
- `resolution_reason` is a stable machine-readable reason, not free-form prose.
- Do not place access tokens, OAuth secrets, credentials, private network addresses or raw transport exception details in either JSON object.

The JSON examples illustrate the contract. UUIDs and timestamps in actual records are generated from the active investigation/run and real execution context, not copied from examples.

## 6. Human-review path

Use the existing review type `application_identity`; do not add a review type, table, function or endpoint.

The review is stage-blocking:

- `blocking_scope`: `stage`
- `can_continue_without_resolution`: `false`
- `required_inputs`: one `single_select` input named `application_choice`
- choices: dynamically generated candidate UUIDs and a final `none_of_these` option

The review event uses the existing `review.required` payload contract. The required input has this shape:

```json
{
  "input_key": "application_choice",
  "input_type": "single_select",
  "label": "Which application did you mean?",
  "required": true,
  "options": [
    {"value": "candidate-uuid", "label": "Candidate application"},
    {"value": "none_of_these", "label": "None of these — provide the official website"}
  ]
}
```

The full event also includes the existing required fields: `review_id`, `review_type`, `reason_code`, `title`, `description`, `requested_action`, `blocking_scope`, `can_continue_without_resolution`, `required_inputs`, and `created_at`.

When the user chooses `none_of_these`, the existing API 9 `resolution_summary` carries the additional official website or explanation. It remains untrusted input. The worker must apply the existing URL validation, DNS/address policy and pinned HTTPS transport before treating it as evidence. A user-provided URL is not self-verifying.

If the user selects a candidate, the worker must re-read and revalidate that candidate's stored identity evidence under the active lease before linking it. Do not trust a stale client label or UUID alone.

The existing `oauth_respond_to_review` function and API 9 contract handle review persistence. Do not write review state directly or invent a new response format.

## 7. Persistence and transaction boundary

All canonical identity writes are owned by the worker and must be lease-fenced.

For a resolved outcome, one short PostgreSQL transaction must:

1. Establish transaction-local lease context using the existing worker lease repository.
2. Lock and verify the current run/lease and owning investigation.
3. Read candidate canonical application rows and verify identity evidence.
4. Create one canonical application row or reuse the verified matching row.
5. Set the investigation's `application_id`.
6. Persist the exact stage `output_json`.
7. Append the existing `stage.completed` event through `oauth_append_event`, with the matching `stage.started` event as causal parent.
8. Commit.

If any operation fails, roll back the complete transaction. No canonical application row, investigation link, stage output or terminal event may be partially committed.

Network, DNS, Composio, browser and LLM work must occur outside this short transaction. Re-check the lease when opening the transaction. The exact lease-fenced RLS/database policy remains the authority for every write.

For `needs_review`, use the existing review-required event and stage lifecycle rules. Persist the stage's `needs_review` state and review record using the existing event/database behavior. Do not create/link a canonical application. The stage must remain resumable through the existing API 9/API 10 lifecycle.

## 8. Existing persistence locations — no schema change

Use only the current schema:

- `oauth_applications`: canonical identity row; use `identity_key`, `canonical_name`, `normalized_name`, `canonical_domain`, `website_url`, `developer_url`, `composio_toolkit_slug`, `aliases`, `metadata`.
- `oauth_investigations.application_id`: canonical application link.
- `oauth_investigation_stage_runs.input_json` and `output_json`: exact versioned stage contracts.
- `oauth_guide_sources`: retrieved source records linked to the existing stage run.
- `oauth_investigation_events`: existing event stream and causal relationships.

Store the identity-policy version and canonical evidence summary in the existing `oauth_applications.metadata` JSONB field. Store investigation-specific candidate analysis and the full stage evidence list in the stage output. Never replace a canonical metadata value or alias list silently when evidence conflicts; route to review.

No new tables, columns, indexes, callable functions, API endpoints, event types, event-envelope fields, stage names or published-guide properties are required or authorized.

## 9. Deterministic-first execution policy

1. Parse the submitted input using the existing API 1 classification/normalization rules.
2. If an explicit URL was supplied, use the existing worker HTTPS transport and approved DNS/SSRF controls to retrieve bounded evidence. Do not make a network request from inside a database transaction.
3. If a name was supplied, search existing canonical records using exact/normalized name and aliases only to produce candidates.
4. Evaluate official evidence and product/domain relationships deterministically.
5. Use the LLM only to propose candidate interpretations or extract structured hints from already retrieved content. The LLM cannot mark evidence verified, assign a trusted identity key, create a canonical row, link an investigation or complete the stage.
6. Verify any LLM-proposed domain through independent official evidence.
7. Resolve only when the evidence is sufficient and non-conflicting. Otherwise request human review.
8. Do not introduce a new general-purpose web search provider or discovery service in this stage merely to avoid review. The absence of an existing independent verification source is a reason to request more information.

## 10. Acceptance criteria

The implementation is not complete until tests demonstrate:

1. Exact input/output contract validation and unknown-field rejection.
2. Domain normalization: lowercase, IDNA, trailing dot and conditional `www.` handling.
3. Subdomains remain distinct absent explicit verified relationship.
4. Shared-hosting and tenant domains are not accepted as provider identity.
5. Submitted names, user-supplied URLs, normalized names, aliases, Composio slugs and LLM hypotheses cannot independently establish identity.
6. Verified existing identity reuses one canonical row.
7. Verified new identity creates one canonical row.
8. Insufficient, ambiguous or conflicting evidence requests review and leaves `application_id` null.
9. A unique-key conflict triggers a fresh read and evidence comparison, not blind reuse.
10. Canonical creation/reuse, investigation link, stage output and stage-completion event are atomic.
11. A stale/expired lease cannot write any part of the stage.
12. API 9 candidate selection is revalidated by the worker before linking.
13. The worker never processes a real queue item using a synthetic test handler.
14. All database integration tests use the disposable PostgreSQL 17 CI database; no shared Supabase/Railway deployment is part of these tests.

## 11. Explicit non-goals

- No new schema or callable database function.
- No new public API operation or event type.
- No change to the 14-field event envelope or 38 event types.
- No new queue, scheduler or worker framework.
- No shared Supabase migration/application.
- No Railway deployment, secret change, production worker enablement or merge.
- No automatic domain ownership claim based only on DNS, a search snippet, an LLM response or a submitted URL.
