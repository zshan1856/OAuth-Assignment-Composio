# Production rollback runbook — Migration 007 capability authorization

Status: operational safeguard for the capability-authorization release. This runbook does not authorize a production change.

## Critical warning

`db/rollback/007_anonymous_capability_authorization_rollback.sql` is a disposable-CI baseline-restoration script. It recreates broad `USING (true)` read policies for `oauth_api` and restores the pre-capability SECURITY DEFINER function bodies and review-state view.

**Never execute that rollback script by itself against a live/shared Supabase database while the API is reachable.** Doing so removes database-enforced workspace isolation. The script is retained because CI must prove that Migration 007 can restore the original disposable schema baseline; that is not the same as a safe production rollback.

## Safe production response

The capability release must not receive a public Railway domain until the WeWeb capability flow, live API checks, and migration are approved. If a production incident occurs after a cutover:

1. **Contain access first.** Disable public ingress to the FastAPI service (or put an independently enforced maintenance block in front of it). Do not rely on CORS as a security boundary. Keep the API unreachable while the incident is assessed.
2. **Keep Migration 007 applied.** Do not run the CI rollback SQL as an initial response. The restrictive RLS policies and capability-aware database functions are the isolation boundary.
3. **Preserve the worker boundary.** The worker uses its separate database role and does not receive browser capability tokens. Do not change worker grants or lease-fenced functions as part of an API rollback unless a separate worker incident requires it.
4. **Prefer a forward fix.** Restore service using a reviewed API build compatible with Migration 007. Verify capability authorization and the database policy behavior before reopening ingress.
5. **If the database migration itself must be reversed**, keep API ingress disabled for the entire operation. Obtain explicit approval for a coordinated application/database rollback plan. The plan must account for the fact that the old prototype API is not capability-aware and must remain inaccessible to untrusted browsers. Do not reopen public access with the prototype `USING (true)` policies.
6. **Re-validate before reopening.** Require a fresh full CI run for the exact code commit, a reviewed schema/policy diff, workspace A/B isolation checks, guide-share isolation checks, API 1–10 authorization checks, API 11 health check, and confirmation that no public endpoint is exposed before those checks pass.

## CI-only use of the rollback script

The CI workflow may apply Migration 007 and then run the rollback script against its disposable PostgreSQL 17 database to verify that the original baseline can be restored. The CI database is synthetic and is destroyed after the job. This test does not certify the script as a safe production rollback.

## Approval gates

Explicit user approval is required before:
- applying Migration 007 to shared Supabase;
- merging PR #57 or PR #58;
- deploying or exposing FastAPI;
- changing WeWeb token/session/share-link behavior;
- executing any production rollback or recovery SQL.

No step in this runbook authorizes those actions by itself.
