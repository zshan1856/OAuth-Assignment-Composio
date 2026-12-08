# Runtime Foundation — Implementation Status

**Status:** Initial API/worker process foundation implemented on a feature branch. Not deployed and not ready for public traffic.

## Implemented in this slice

- Python package metadata with a single installed distribution version (0.1.0).
- FastAPI application factory and API 11 GET /api/v1/health.
- Health response uses the exact four-field healthy contract and installed package metadata version.
- API 11 performs a bounded read-only PostgreSQL session_user probe and is healthy only when the authenticated login is exactly oauth_api; it does not call OpenAI, Playwright or worker health.
- Missing API database configuration or failed DB connectivity returns the shared generic service_unavailable/503 envelope.
- Package metadata absence/invalidity prevents API startup.
- Exact approved CORS origin/method/header allowlist is wired into FastAPI; actual WeWeb preview iframe Origin still needs browser verification.
- API and worker database settings are separate; worker settings do not fall back to DATABASE_URL.
- Worker lifecycle cancellation primitive is covered by a test. The worker CLI intentionally refuses to start because no lease-fenced queue consumer exists yet.
- Tests mock database connectivity; no Supabase or shared database was accessed.

## Explicitly not implemented

- No investigation API routes other than API 11.
- API 1 has its own atomic create repository and transactional writes; the remaining investigation APIs, queue claims and lease renewals are not implemented in this slice. No shared Supabase migration has been applied.
- No actual worker queue consumer or nine-stage orchestration.
- No provider/Composio integration, URL fetching, DNS pinning, Playwright or artifact resolver.
- API 1 write connections enforce the approved 2-second lock timeout, 5-second statement timeout and 10-second transaction timeout. API 11 retains its separate 2-second statement timeout.
- API 11 rejects query strings and request bodies at the ASGI boundary with the shared 422 validation envelope; it does not drain arbitrary request bodies. Ingress/WAF rate limiting remains unimplemented and must provide API 11 HTTP 429 responses using the shared error envelope and bounded Retry-After header.
- No Railway service configuration, secrets, deployment, telemetry destination or log-retention configuration.
- No WeWeb frontend or synthetic-only UI warning.

## Local verification

Run from the repository root:

\`\`\`bash
python -m pip install -e ".[test]"
python -m unittest discover -s tests -p 'test_*.py' -v
\`\`\`

Run the API locally only with an API-role PostgreSQL DSN configured:

\`\`\`bash
oauth-investigation-api
\`\`\`

The worker entry point currently exits non-zero by design. Do not deploy it until the queue consumer and lease-fenced work loop are implemented.

## Security boundaries

- Do not use Supabase service_role.
- Configure only a dedicated oauth_api DSN for the API and a separate oauth_worker DSN for the worker when its consumer is implemented.
- Never commit real credentials; .env.example contains empty placeholders only.
- This branch is not permission to access shared Supabase or deploy to Railway.
