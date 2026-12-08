# API 1.1 — Request validation implementation status

Status: **Implemented as a bounded request-validation increment; CI validation pending.**

## Included

- Strict Pydantic request model for the approved API 1 body:
  - required `application_input`, 1–2,048 characters;
  - optional `scenario_description`, up to 4,000 characters;
  - unknown fields rejected;
  - strict string types (no implicit coercion);
  - whitespace-only application input rejected;
  - original submitted application input preserved exactly after validation.
- An ASGI body-size guard for `POST /api/v1/investigations`.
- The body guard enforces the exact 8 KiB limit before JSON/Pydantic parsing, including requests without a trustworthy Content-Length header.
- Oversized bodies return the approved sanitized `validation_error` HTTP 422 envelope.
- Unit/HTTP tests use no database, DNS, HTTP fetch or external provider.

## Explicitly not included

- The API 1 route is not registered yet.
- The required `Idempotency-Key` header will be wired into the route in a later increment; no key format or maximum length is invented here.
- No URL/name classification or URL normalization yet.
- No DNS preflight, address-policy checks, connection pinning, redirects or network egress controls yet.
- No database repository, investigation/run writes, idempotency transaction or response replay yet.
- No worker changes, shared Supabase access, migration, Railway configuration or deployment.

## Approved DNS two-layer approach

The agreed design is:
1. API 1 performs bounded DNS/address-policy preflight before accepting an explicitly supplied HTTPS URL, so a request-time prohibited destination can be rejected with HTTP 422.
2. The worker independently repeats DNS validation and enforces connection pinning immediately before every outbound connection.
3. If DNS changes after API acceptance, the worker blocks the connection and records the appropriate existing investigation/source outcome. It must not trust the earlier preflight result.

The preflight decision is advisory for acceptance only; it never authorizes the worker's later connection.

## Frozen architecture

No table, column, callable database function, endpoint, event type, event-envelope field, investigation stage or guide property is added by this increment. It introduces no database migration and makes no shared Supabase changes.
