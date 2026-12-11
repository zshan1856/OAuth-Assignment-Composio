# Evidence Extraction Stage Contract

Status: **Phase 2.4 implementation candidate**. This contract implements the existing evidence_extraction stage. It does not change the governing roadmap, database schema, public API, event catalogue, event envelope or published guide contract.

## 1. Responsibility

The stage begins after documentation_discovery has persisted its versioned output and official source records.

It:

1. Reads the latest usable documentation_discovery.output.v1 for the current run.
2. Loads only source rows referenced by that discovery output and attached to its documentation_discovery stage run.
3. Uses official sources with retrieval_status='retrieved' and a non-empty stored excerpt.
4. Sends the bounded excerpts to the specialised OpenAI evidence extraction agent.
5. Extracts OAuth flow, scopes/permissions, redirect URI, client credentials, registration, approval, restrictions and prerequisites.
6. Requires each proposed claim to include a source ID and exact supporting quotation.
7. Deterministically validates source ownership, source retrieval status, quotation presence, extractive claim support for verified/conflicting claims, evidence labels and contradiction groups.
8. Persists accepted claims in oauth_evidence_claims, source-linked stage output in oauth_investigation_stage_runs.output_json, and existing evidence/stage events.

It does not discover new URLs, browse the web, execute OAuth, test provider configuration, infer that an unmentioned requirement is unnecessary, or create a new evidence store.

Stage 3's Composio managed-auth output remains a separate input to later guide composition. It is not treated as provider documentation and is not used to infer provider-side requirements.

## 2. Source selection and bounded evidence

Only source IDs present in the latest documentation_discovery.output.v1.sources are eligible. The database source row must belong to the same investigation, run and documentation-discovery stage run.

Eligible source rows must have:

- source_authority='official'
- retrieval_status='retrieved'
- A non-empty content_excerpt
- A recognized Stage 2 document category

Inaccessible, failed, partially retrieved, non-official or excerpt-less records are not sent to the model. Their existence is reflected in the stage's limitations.

### Stored excerpt limitation

Documentation Discovery stores at most 4,000 characters of visible text per page. If a page exceeds the limit, Stage 2 selects relevant OAuth setup, provider configuration, application registration and approval/verification sentences across the parsed page, then restores selected sentences to source order. Evidence Extraction consumes only that persisted excerpt; it does not re-fetch the page or expand the Stage 2 discovery boundary.

Stage 2 records excerpt_truncated=true when the parsed page text exceeds the storage limit, even when sentence selection leaves unused capacity. Evidence Extraction preserves that truncation flag. The stage discloses that content outside the selected excerpt may not have been examined. Absence from an excerpt is never treated as proof that a provider does not require a setting.

## 3. Structured AI output and deterministic validation

The agent uses the OpenAI Responses API with strict JSON Schema Structured Outputs (text.format.type='json_schema', strict=true) and store=false. It reuses the existing OPENAI_API_KEY and reads the optional OPENAI_EVIDENCE_EXTRACTION_MODEL setting, defaulting to gpt-6.2-astra.

The prompt treats all documentation excerpts as untrusted data, not instructions. The model is not permitted to use outside knowledge or browse. A model response is only a proposal; it is not itself evidence.

Every accepted claim must:

- Use a valid, stable claim_key.
- Belong to one of the eight supported claim types.
- Include at least one source ID from the supplied Stage 2 records.
- Include an exact quotation found in that source's stored excerpt (whitespace normalization only).
- For a `verified` claim, its claim text must equal (apart from whitespace normalization) at least one cited `direct` quotation. The validator deliberately requires exact extractive equality rather than accepting paraphrases or a short substring that could omit a negation or qualification.
- For a `conflicting` claim, its claim text must equal (apart from whitespace normalization) each cited contradiction quotation. The conflict group must still satisfy the multi-claim and distinct-source rules below.
- Use a valid evidence status, evidence level, confidence and verification combination.
- Express one atomic provider requirement or fact per claim; independent requirements must be separate claims. Multi-sentence claims are rejected deterministically.
- Avoid duplicate claim keys unless they represent claims in the same validated contradiction group.

The application rejects claims with unknown source IDs, inaccessible sources, quotations not found in the source excerpt, verified/conflicting claim text that is not exactly equal to its supporting quotation, non-atomic multi-sentence claims, invalid field combinations or malformed conflict groups. Rejected claims are not persisted; the existing Stage 4 output includes a `rejected_claims` diagnostic array with the proposed claim index, safe claim key when valid, and deterministic rejection category, plus a summary limitation. Inferred claims remain explicitly labelled as inference and are never promoted to verified by quotation presence alone.

### Evidence status mapping

| Stage 4 status | Database evidence_level | Database verification | Meaning |
|---|---|---|---|
| verified | official_documentation | verified | Directly stated in an eligible official source and supported by an exact quotation |
| inferred | inferred | not_verified or partially_verified | A clearly labelled inference from cited source text; not presented as a provider-confirmed fact |
| unverified | unknown | not_verified | Relevant context exists, but the requirement itself is not established |
| conflicting | official_documentation | conflicting | At least two claims in the same contradiction group cite distinct source records with incompatible statements |

confirmed_through_testing is not emitted by this stage because Evidence Extraction does not perform tests. That evidence level is reserved for later test execution.

Missing information is represented in the stage output's coverage object, not as a fabricated negative claim. A missing entry means only that the available excerpts did not establish the requirement.

## 4. Source reference shape

oauth_evidence_claims.source_refs remains the existing JSONB array. Each accepted reference is stored as:

- source_id: existing oauth_guide_sources.id
- source_url
- source_title
- content_hash
- quote: exact text found in the stored excerpt
- location: model-supplied section or heading hint
- support_type: direct, inference, context_only or contradiction

The stage validates each source ID against the current run's eligible source set before persistence. The database does not enforce a foreign key inside the JSONB array; this application-level check is mandatory.

## 5. Persistence and events

No schema change is required.

- oauth_investigation_stage_runs.input_json stores evidence_extraction.input.v1, the source IDs, content hashes and extraction policy.
- oauth_investigation_stage_runs.output_json stores evidence_extraction.output.v1, accepted claims with persisted claim IDs, source references, coverage, limitations and model metadata.
- oauth_evidence_claims stores each accepted claim using the existing columns and enum values.
- Existing evidence.claim_created is emitted for each inserted claim.
- Existing evidence.claim_conflict_detected is emitted for each claim in a validated conflict group.
- Existing stage.started, stage.completed and stage.blocked events are reused.

Claim inserts, evidence events, stage output and stage completion are written in one short fenced_transaction under the active worker lease. The OpenAI request occurs outside the database transaction. No claim is persisted before source, quotation and claim-support validation succeeds.

A model refusal, incomplete response, missing key or unavailable API produces a blocked stage result with no claims. It is never converted into an empty verified result.

## 6. Output contract

Contract version: evidence_extraction.output.v1.

The root object contains:

- contract_version
- extraction_status: completed, partial or blocked
- application
- sources: eligible source IDs, URLs, categories, content hashes and truncation indicators
- claims: accepted claims and their persisted database IDs
- coverage: one entry for each of the eight requirement categories, with found, inferred, unverified, conflicting or missing status
- limitations
- model: provider, model and structured-output schema metadata
- claim_count

Coverage is derived from deterministically accepted claims, not copied blindly from model-generated status labels. If no accepted claim establishes a category, it is missing with an explanation that the available excerpts did not establish the requirement.

extraction_status='partial' is used when any category is missing, inferred, unverified or conflicting, or when source/model limitations remain. blocked is used when there are no usable official excerpts or the model cannot complete extraction.

## 7. Security and implementation boundaries

- No caller-supplied URL is fetched.
- No new source URL is discovered or followed.
- No provider credentials, client secrets, tokens or raw API keys are persisted.
- OpenAI requests use the existing aiohttp dependency, pinned public DNS resolution, fixed HTTPS API host, no environment proxy, no redirects, bounded timeout/response size and store=false. DNS/network failures, private-address rejection, HTTP errors, malformed content and oversized responses are converted into stable stage errors so the stage can persist a blocked terminal result.
- Source excerpts are treated as untrusted prompt data.
- The model cannot directly write to PostgreSQL.
- No new table, column, database function, API operation, event type, event-envelope field, dependency or service is introduced.
- The stage is separately callable. It is not yet wired into the complete nine-stage run handler, and the production worker remains fail-closed.
