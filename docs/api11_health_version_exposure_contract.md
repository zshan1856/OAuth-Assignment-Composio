# API 11 — Health, Version and Deployment Exposure Contract

Status: **Approved by the user on 2026-12-07.** This document freezes the API health response, liveness/readiness checks, version source and deployment exposure policy. It is a documentation contract; it does not implement the route or configure Railway.

## 1. Route and response

Route: `GET /api/v1/health`.

- No request body, query parameters or idempotency header.
- Healthy response: HTTP 200.
- Readiness failure: HTTP 503 using the existing shared five-field error envelope.
- The endpoint is publicly reachable; it does not require application authentication.

Healthy response:

```json
{
  "status": "healthy",
  "service": "oauth-investigation-api",
  "version": "1.0.0",
  "timestamp": "ISO-8601 timestamp"
}
```

The four response properties and service identifier are fixed. `timestamp` is generated at request time as an ISO-8601 timestamp. `version` is the installed API package release version, as specified below.

The unhealthy response must use the shared safe error envelope and must not reveal environment variables, hostnames, database connection strings, provider credentials, exception text, internal dependency details or network topology. The existing shared error registry defines the safe public error shape. API 11 readiness failure is HTTP 503; it does not introduce a new error code.

## 2. Version source

The API release version is defined in the API Python package's installed package metadata.

Requirements:

1. The API package declares its release version in its package metadata (for example, the `version` field in `pyproject.toml`).
2. The built deployment artifact includes that package metadata.
3. At runtime, API 11 reads the installed distribution version from package metadata; it does not read a separately configured Railway environment variable as an override.
4. Do not expose commit SHAs, build identifiers, deployment IDs, branch names or other build internals in the health response.
5. If the expected package metadata is absent or invalid, the API process fails startup rather than serving a fabricated or misleading version.

The example `1.0.0` is illustrative; the actual value must match the release metadata of the built API package. The repository currently has no implemented API package/version mechanism, so the rule is approved but implementation remains outstanding.

## 3. Liveness and readiness

### Liveness

Liveness means the API process and event loop are responsive enough to serve the health request. It must not depend on OpenAI, Playwright, or worker execution.

### Readiness

Readiness succeeds only when:

- required API configuration is present; and
- a lightweight PostgreSQL connectivity check succeeds.

Use a bounded, read-only connectivity check. Do not perform domain writes, scan tables, run migrations, or call a heavyweight query.

If required configuration is missing or PostgreSQL connectivity cannot be confirmed, return HTTP 503 with the generic safe error response. Do not disclose which secret/configuration value is missing, connection strings, raw driver exceptions or database topology.

Do not call OpenAI or launch Playwright as part of health. These are not API readiness checks and could make the endpoint slow or unstable.

API health says nothing about the separate Python worker. Do not report worker health or imply that investigation execution is operational. No worker heartbeat, table, endpoint or event is added by this contract.

## 4. Deployment exposure policy

The health route is **publicly reachable** and requires no application authentication.

This is intentional for the public prototype and permits Railway deployment healthchecks and external uptime monitors to query the same endpoint. The public response is limited to the fixed four-field healthy response or the shared generic safe error envelope.

The route must not become a diagnostic endpoint. In particular, it must never return environment/configuration values, hostnames, database details, provider status payloads, stack traces, raw exceptions, worker lease information, internal IP addresses or dependency internals.

Railway's API service should use `/api/v1/health` as its deployment healthcheck path. A successful Railway deployment healthcheck is not continuous uptime monitoring and does not prove the separate worker is healthy. Continuous monitoring, if desired, is configured separately and does not change this API contract.

## 5. Scope and architecture

- No database table, column, callable function, public endpoint, investigation stage, event type or event-envelope field is added.
- No table write is performed; PostgreSQL connectivity is read-only.
- No separate worker health endpoint or heartbeat is introduced.
- The route remains `GET /api/v1/health`; no query/body/authentication contract is added.
- The service identifier, response shape, check scope and HTTP statuses remain as approved in the consolidated contract.

## 6. Required implementation tests

Before enabling the route in a deployed environment, test at least:

1. Healthy response has exactly `status`, `service`, `version`, and `timestamp`.
2. Service identifier is exactly `oauth-investigation-api`.
3. Version equals the installed package metadata version, not an environment-variable override.
4. Missing/invalid package metadata prevents startup.
5. Timestamp is valid ISO-8601 and generated per response.
6. Responsive API with valid required configuration and successful lightweight PostgreSQL check returns HTTP 200.
7. Missing required configuration returns HTTP 503 with the shared safe envelope.
8. PostgreSQL connectivity failure/timeout returns HTTP 503 with the shared safe envelope.
9. Health checks do not call OpenAI, launch Playwright, or query worker health.
10. Response and logs do not disclose secrets, environment values, hostnames, connection strings, internal addresses, raw exceptions or dependency internals.
11. Route is reachable without application authentication.
12. Request body/query parameters are not accepted as part of this contract.
13. Railway deployment healthcheck can use the configured path; this is deployment configuration validation, not a claim that Railway continuously monitors the service.

Approval of this contract is not evidence that the route, package metadata or Railway healthcheck configuration has been implemented or tested.

## 7. Related contracts

- `docs/phase_a4_2_implementation_contract_freeze.md`
- `docs/error_registry_http_status_matrix.md`
