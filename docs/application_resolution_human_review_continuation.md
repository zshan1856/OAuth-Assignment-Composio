# Phase 2.1B — Human-review continuation

Status: implementation candidate on a draft PR stacked on Phase 2.1A. No shared database or deployment is changed.

## Scope

This increment completes the human-review continuation path for the existing `application_resolution` stage without changing the approved API, event, stage, or database contracts.

## Continuation behavior

1. The initial stage creates the existing stage-blocking `application_identity` review with a server-owned `single_select` catalogue.
2. The user responds through the existing API 9 route and `oauth_respond_to_review` function. The worker does not write review state.
3. API 10 resumes the same investigation run using the existing resume marker and PostgreSQL queue.
4. The worker reads the completed review response from the latest Application Resolution stage attempt.
5. A selected application ID must be present in the persisted review option catalogue and is then matched against current candidate rows.
6. The selected canonical application is re-read under the active worker lease. Its `domain.v1` identity key and stored official evidence are independently revalidated before the investigation link is written.
7. `none_of_these` may carry an HTTPS website in API 9's existing `resolution_summary`. The worker validates and fetches it using the existing pinned HTTPS transport. A successful HTTP response remains unverified and cannot create or link an application without an independent trusted verifier.
8. When no independent official verification exists, the stage remains blocked and requests a new existing review; it does not invent a canonical record.

## Stale-review protection

The worker snapshots the latest Application Resolution stage's complete `review_state` and review option catalogue before any outbound fetch. Inside the final lease-fenced transaction it locks the same stage row and compares the persisted JSONB state with the snapshot.

- Missing, replaced, or changed review state raises `ApplicationResolutionStaleReviewError`.
- No application link, canonical row, stage output, or terminal event is committed from a stale review snapshot.
- The worker can safely retry using a fresh snapshot and the existing lease lifecycle.
- The comparison is defense in depth; API 9's first-valid-response behavior and API 10's existing run-lock/resume rules remain authoritative.

## Persistence

- The exact API 9 review response remains in the existing stage `review_state`.
- Stage input/output continue to use the approved versioned JSON contracts.
- User-submitted website evidence is represented as `user_supplied_input`, `source_authority: unknown`, `verification_status: not_verified`, and `supports: candidate_discovery_only`.
- No new table, column, function, API endpoint, event type, event-envelope field, stage, or guide property is added.

## Validation added

Disposable PostgreSQL 17 integration tests cover:

- Multiple verified candidate applications lead to a blocking review.
- API 9 rejects a stale/foreign candidate value not present in the server-owned option list.
- A valid candidate choice resumes the same run and links only the selected candidate after official-evidence revalidation.
- Repeated stage invocation returns the existing completed output without duplicating attempts or lifecycle events.
- `none_of_these` with a user-supplied HTTPS URL invokes the safe fetch path but does not create or link a canonical application based on reachability.
- A review-state mutation between snapshot and persistence is rejected; retry uses the fresh persisted snapshot.

All PostgreSQL tests use synthetic fixtures in the disposable CI database. They do not validate shared Supabase, Railway, WeWeb, or external-provider behavior.

## Explicit boundaries

- No shared Supabase migration or data change.
- No Railway service/secret/deployment change.
- No production queue processing or worker CLI enablement.
- No merge.
- The deterministic official-identity verifier remains an unregistered dependency. New identities without independently verified official evidence continue to human review.
- The full nine-stage investigation orchestrator remains unregistered; production worker startup remains fail-closed.
