> **Security amendment — APIs 6–8 (2026-12-09):** This document is subject to and MUST be read with [the Anonymous Capability Access Contract](anonymous_capability_access_contract.md). That contract supersedes any earlier statement here that describes this operation as public, unauthenticated, globally readable, or lacking user/workspace isolation. APIs 6–8 require the investigation-specific read-only guide-share capability; a workspace management token is not a substitute. Guide-version IDs must be scoped through their parent investigation. The security amendment changes authorization requirements only; preserve this document's request/response validation and domain-specific rules unless the capability contract explicitly states otherwise.

---

# APIs 6–8 — Published guide read contract

Status: approved Phase A.4.1 Blocker 4 contract. These read-only API shapes and metadata derivation rules are frozen. No schema migration or architecture-count change is required.

## Shared metadata rules

A row in private.oauth_guide_versions represents a published immutable guide version. guide_status is derived as "published"; it is not stored. Draft and failed attempts have no published version row.

The complete guide is persisted in guide_json JSONB. schema_version, readiness_score, readiness_breakdown, content_hash and published_at come from the matching guide-version row. content_hash is the SHA-256 hash of the final published JSONB after oauth_publish_guide injects canonical application, source-run and version metadata.

For each version, validation metadata is derived from the successful guide_validation stage belonging to that version's source_run_id:
- validation_report is the selected stage output_json, unchanged.
- validated_at is the selected stage completed_at.
- Only stage_name='guide_validation', status='completed', completed_at IS NOT NULL qualifies.
- If multiple successful attempts exist, choose greatest attempt_number, then completed_at DESC.
- If no successful validation stage exists, both fields are null. Do not invent a report or timestamp. This is defensive behavior for legacy/incomplete records; new workflow runs must complete validation before publication.
- The nested validation-report schema remains owned by the guide-validation stage contract; these endpoints preserve its JSON object unchanged.

change_summary is computed at read time against the immediately preceding published version for the same investigation (greatest lower version_number). Exact shape:
    {"kind":"initial","previous_version_number":null,"changed_sections":["agent_vs_human","approval"]}
For the first version, kind='initial', previous_version_number=null, and changed_sections contains every top-level guide section except root metadata, sorted lexicographically. For later versions, kind='revision', previous_version_number is the preceding version number, and changed_sections contains only top-level keys whose JSON values differ, sorted lexicographically. Root metadata is excluded because publication injects investigation_run_id and guide_version; these generated values must not make every version appear substantively changed. An empty changed_sections array is valid. No summary is stored or backfilled.

## API 6 — Latest published guide metadata

GET /api/v1/investigations/{investigation_id}/guide

HTTP 200 response (exact keys):
    {
      "investigation_id":"UUID","guide_version_id":"UUID","version_number":2,
      "schema_version":"1.0","guide_status":"published","readiness_score":85,
      "readiness_breakdown":{},"content_hash":"64-character lowercase SHA-256 hex",
      "published_at":"ISO-8601 timestamp","validated_at":"ISO-8601 timestamp or null",
      "validation_report":{},
      "change_summary":{"kind":"revision","previous_version_number":1,"changed_sections":["readiness"]}
    }
readiness_score may be null. validation_report and validated_at follow the shared null behavior. Full guide_json is not returned here.
Errors: 404 investigation_not_found if the investigation does not exist; 404 guide_not_found if it exists but has no published version.

## API 7 — Published guide version history

GET /api/v1/investigations/{investigation_id}/guide-versions?limit=20&offset=0

Returns version summaries only, newest first; never embeds guide_json. limit defaults to 20 and must be 1–100; offset defaults to 0 and must be >=0. Unknown query parameters are rejected. total counts all published versions before pagination. has_more is true exactly when offset + returned item count < total.

HTTP 200 response (exact shape):
    {
      "investigation_id":"UUID",
      "versions":[{
        "guide_version_id":"UUID","version_number":2,"schema_version":"1.0",
        "guide_status":"published","readiness_score":85,"readiness_breakdown":{},
        "content_hash":"64-character lowercase SHA-256 hex","published_at":"ISO-8601 timestamp",
        "validated_at":"ISO-8601 timestamp or null","validation_report":{},
        "change_summary":{"kind":"revision","previous_version_number":1,"changed_sections":["readiness"]}
      }],
      "pagination":{"limit":20,"offset":0,"total":2,"has_more":false}
    }
An investigation with no published versions returns 200 with versions=[] and total=0.
Errors: 404 investigation_not_found if the investigation does not exist; 422 validation_error for invalid pagination or unknown query parameters.

## API 8 — Exact published guide version

GET /api/v1/guide-versions/{guide_version_id}

HTTP 200 response (exact keys):
    {
      "investigation_id":"UUID","guide_version_id":"UUID","source_run_id":"UUID",
      "version_number":2,"schema_version":"1.0","guide_status":"published",
      "readiness_score":85,"readiness_breakdown":{},
      "content_hash":"64-character lowercase SHA-256 hex","published_at":"ISO-8601 timestamp",
      "validated_at":"ISO-8601 timestamp or null","validation_report":{},
      "change_summary":{"kind":"revision","previous_version_number":1,"changed_sections":["readiness"]},
      "guide_json":{
        "schema_version":"1.0","application":{},"scenario":{},"managed_auth":{},"overview":{},
        "readiness":{},"estimates":{},"prerequisites":[],"oauth_configuration":{},
        "setup_steps":[],"approval":{},"blockers":[],"agent_vs_human":{},"testing":{},
        "sources":[],"evidence_summary":{},"limitations":[],"metadata":{}
      }
    }
guide_json is returned exactly as persisted; do not reconstruct, normalize, redact or mutate it.
Error: 404 guide_version_not_found if the version UUID does not exist.

## Shared errors, access and query rules

Errors use the existing envelope:
    {"error":{"code":"guide_not_found","message":"Published guide not found.","details":null,"retryable":false,"request_id":"UUID"}}

All three are read-only GET operations using existing oauth_api SELECT grants/RLS. API 6/7 verify the investigation exists before distinguishing missing investigation from an existing investigation with no versions. API 8 filters by exact guide-version UUID. Validation lookup uses that version's source_run_id; change summary compares with the previous version for the same investigation. Use bound SQL parameters.

| Public field | Existing source |
|---|---|
| guide_version_id | oauth_guide_versions.id |
| investigation_id | oauth_guide_versions.investigation_id |
| source_run_id (API 8) | oauth_guide_versions.source_run_id |
| version_number | oauth_guide_versions.version_number |
| schema_version | oauth_guide_versions.schema_version |
| guide_status | Derived as published from existence of version row |
| guide_json | oauth_guide_versions.guide_json JSONB |
| readiness_score | oauth_guide_versions.readiness_score |
| readiness_breakdown | oauth_guide_versions.readiness_breakdown |
| content_hash | oauth_guide_versions.content_hash |
| published_at | oauth_guide_versions.published_at |
| validation_report | Successful guide_validation stage output_json |
| validated_at | Successful guide_validation stage completed_at |
| change_summary | Comparison with preceding immutable guide_json |

No new columns, tables, functions, stages, events or endpoints are introduced. The nine-table/five-callable-function/eleven-endpoint/nine-stage architecture is unchanged.