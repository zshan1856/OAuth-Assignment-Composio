# API 1.1 — Request validation implementation status

Status: **Frozen application-submission contract implemented; CI follow-up in progress after updating legacy PostgreSQL fixtures.**

## Current public request body

- Required `application_name`: strict string, 1–2,048 characters, nonblank after trimming for validation; exact submitted value is preserved.
- Required `official_website_url`: strict string, 1–2,048 characters, explicit HTTPS URL only; existing syntax validation, normalization and URL restrictions apply.
- Optional `scenario_description`: strict string or null, up to 4,000 characters.
- Unknown properties are rejected; implicit type coercion is disabled.
- The complete API 1 request body remains limited to 8 KiB.
- `Idempotency-Key` remains required by the existing API 1 route.

Example:

```json
{
  "application_name": "WhatsApp Business Platform",
  "official_website_url": "https://whatsappbusiness.com/",
  "scenario_description": "Integrate WhatsApp messaging into our application."
}
```

## Persistence mapping

- `application_name` -> exact value in `oauth_investigations.submitted_input`.
- `official_website_url` -> normalized HTTPS URL in existing `oauth_investigations.submitted_url`.
- Exact original homepage string -> `oauth_investigations.scenario_input.submission_metadata.official_website_url_original`.
- Optional scenario -> `oauth_investigations.scenario_input.scenario_description`.
- No new database table, column, function, endpoint, event type, stage or Guide JSON property is introduced.

The original URL and normalized fetch URL remain distinguishable. The submitted homepage is an untrusted starting claim, not proof of official identity.

## Validation and trust boundaries

1. FastAPI validates the request shape and URL syntax.
2. API 1 performs the existing bounded DNS/address-policy preflight against the normalized homepage hostname before database creation.
3. The worker independently revalidates DNS and pins the actual connection before outbound fetches.
4. Stage 1 independently verifies that the homepage identifies the submitted application and that developer documentation is legitimately related.
5. Insufficient or conflicting evidence continues to fail closed to the existing `needs_review` lifecycle.

DNS preflight does not establish ownership or authorize a later worker connection.

## Scope

- The API 1 response and its immutable creation-time snapshot remain unchanged.
- The existing API 1 idempotency transaction remains atomic; the request hash now covers the application name, exact homepage string, scenario and workspace capability hash.
- No WeWeb configuration has been performed. The user will update the form and workflow manually with guided instructions.
- No shared Supabase changes, migrations, Railway configuration, deployment, worker activation or PR merge are part of this work package.

## Required tests

- Required-field presence and blank rejection.
- Strict types, unknown fields and field-length boundaries.
- HTTPS-only URL syntax, prohibited schemes, user information, IP literals and non-default ports.
- Original versus normalized homepage provenance.
- DNS preflight before repository creation and sanitized rejection.
- Atomic persistence, idempotency replay and conflict behavior.
- Disposable PostgreSQL CI only; never use shared Supabase for these tests.

## CI follow-up\n\nRun #726 completed with 19 test errors because API 2–10 PostgreSQL integration fixtures still instantiated the removed `application_input` field, plus one whitespace fixture used literal backslash characters. The existing fixtures have been updated to supply the new required application name and synthetic HTTPS homepage; the whitespace test now uses actual tab/newline characters. No product runtime or database schema failure was reported by those errors. Re-run the full PostgreSQL 17 workflow on the final branch head before declaring this work package validated.\n\n## Frontend handoff

WeWeb must submit exactly `application_name`, `official_website_url`, and optional `scenario_description`. It must continue to send the existing `Idempotency-Key` and workspace management capability headers. The API response shape is unchanged.