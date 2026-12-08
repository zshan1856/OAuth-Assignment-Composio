"""Read-only PostgreSQL projections for published guide APIs 6–8."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg

from .capabilities import set_capability_context


class InvestigationNotFoundError(Exception):
    """The requested investigation does not exist."""


class GuideNotFoundError(Exception):
    """The investigation exists but has no published guide version."""


class GuideVersionNotFoundError(Exception):
    """The requested immutable guide version does not exist."""


# Keep the projection explicit. The JSONB guide itself is selected only for API 8.
_GUIDE_PROJECTION = """
    SELECT
        g.id,
        g.investigation_id,
        g.source_run_id,
        g.version_number,
        g.schema_version,
        g.guide_json,
        g.readiness_score,
        g.readiness_breakdown,
        g.content_hash,
        g.published_at,
        validation.output_json AS validation_report,
        validation.completed_at AS validated_at,
        CASE
          WHEN previous.version_number IS NULL THEN
            jsonb_build_object(
              'kind', 'initial',
              'previous_version_number', NULL,
              'changed_sections', (
                SELECT COALESCE(jsonb_agg(keys.key ORDER BY keys.key), '[]'::jsonb)
                FROM jsonb_object_keys(g.guide_json) AS keys(key)
                WHERE keys.key <> 'metadata'
              )
            )
          ELSE
            jsonb_build_object(
              'kind', 'revision',
              'previous_version_number', previous.version_number,
              'changed_sections', (
                SELECT COALESCE(jsonb_agg(keys.key ORDER BY keys.key), '[]'::jsonb)
                FROM jsonb_object_keys(g.guide_json) AS keys(key)
                WHERE keys.key <> 'metadata'
                  AND g.guide_json -> keys.key
                      IS DISTINCT FROM previous.guide_json -> keys.key
              )
            )
        END AS change_summary
    FROM private.oauth_guide_versions AS g
    LEFT JOIN LATERAL (
        SELECT s.output_json, s.completed_at
        FROM private.oauth_investigation_stage_runs AS s
        WHERE s.run_id = g.source_run_id
          AND s.stage_name = 'guide_validation'
          AND s.status = 'completed'
          AND s.completed_at IS NOT NULL
        ORDER BY s.attempt_number DESC, s.completed_at DESC
        LIMIT 1
    ) AS validation ON TRUE
    LEFT JOIN LATERAL (
        SELECT old.version_number, old.guide_json
        FROM private.oauth_guide_versions AS old
        WHERE old.investigation_id = g.investigation_id
          AND old.version_number < g.version_number
        ORDER BY old.version_number DESC
        LIMIT 1
    ) AS previous ON TRUE
"""


class Api6To8Repository:
    """Read immutable guide versions and derive the frozen public metadata."""

    def __init__(
        self,
        database_url: str,
        *,
        connect: Callable[..., Any] = psycopg.connect,
        connect_timeout_seconds: int = 3,
        statement_timeout_ms: int = 5_000,
        capability_hash: bytes | None = None,
    ) -> None:
        self._database_url = database_url
        self._connect = connect
        self._connect_timeout_seconds = connect_timeout_seconds
        self._statement_timeout_ms = statement_timeout_ms
        if capability_hash is not None and len(capability_hash) != 32:
            raise ValueError("Guide capability hash must be 32 bytes.")
        self._capability_hash = capability_hash

    def _connection(self):
        options = f"-c statement_timeout={int(self._statement_timeout_ms)}"
        return self._connect(
            self._database_url,
            connect_timeout=self._connect_timeout_seconds,
            options=options,
        )

    @staticmethod
    def _verify_api_role(connection: Any) -> None:
        role = connection.execute("SELECT session_user").fetchone()
        if role != ("oauth_api",):
            raise psycopg.OperationalError(
                "API database connection must authenticate as oauth_api."
            )

    @staticmethod
    def _version_item(row: tuple[Any, ...]) -> dict[str, Any]:
        (
            guide_version_id,
            investigation_id,
            source_run_id,
            version_number,
            schema_version,
            guide_json,
            readiness_score,
            readiness_breakdown,
            content_hash,
            published_at,
            validation_report,
            validated_at,
            change_summary,
        ) = row
        return {
            "guide_version_id": str(guide_version_id),
            "investigation_id": str(investigation_id),
            "source_run_id": str(source_run_id),
            "version_number": version_number,
            "schema_version": schema_version,
            "guide_json": guide_json,
            "readiness_score": readiness_score,
            "readiness_breakdown": readiness_breakdown,
            "content_hash": content_hash,
            "published_at": published_at,
            "validated_at": validated_at,
            "validation_report": validation_report,
            "change_summary": change_summary,
        }

    @staticmethod
    def _metadata_item(row: tuple[Any, ...]) -> dict[str, Any]:
        item = Api6To8Repository._version_item(row)
        item.pop("source_run_id")
        item.pop("guide_json")
        return item

    def get_latest_guide(self, investigation_id: UUID) -> dict[str, Any]:
        with self._connection() as connection:
            connection.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            )
            if self._capability_hash is not None:
                set_capability_context(connection, self._capability_hash, "guide")
            self._verify_api_role(connection)
            exists = connection.execute(
                """
                SELECT id FROM private.oauth_investigations WHERE id = %s
                UNION ALL
                SELECT investigation_id AS id
                FROM private.oauth_api_guide_access
                WHERE investigation_id = %s
                LIMIT 1
                """,
                (investigation_id, investigation_id),
            ).fetchone()
            if exists is None:
                raise InvestigationNotFoundError

            row = connection.execute(
                _GUIDE_PROJECTION
                + " WHERE g.investigation_id = %s"
                  " ORDER BY g.version_number DESC LIMIT 1",
                (investigation_id,),
            ).fetchone()
            if row is None:
                raise GuideNotFoundError

        item = self._metadata_item(row)
        return {
            "investigation_id": item["investigation_id"],
            "guide_version_id": item["guide_version_id"],
            "version_number": item["version_number"],
            "schema_version": item["schema_version"],
            "guide_status": "published",
            "readiness_score": item["readiness_score"],
            "readiness_breakdown": item["readiness_breakdown"],
            "content_hash": item["content_hash"],
            "published_at": item["published_at"],
            "validated_at": item["validated_at"],
            "validation_report": item["validation_report"],
            "change_summary": item["change_summary"],
        }

    def list_guide_versions(
        self, investigation_id: UUID, *, limit: int = 20, offset: int = 0
    ) -> dict[str, Any]:
        with self._connection() as connection:
            connection.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            )
            if self._capability_hash is not None:
                set_capability_context(connection, self._capability_hash, "guide")
            self._verify_api_role(connection)
            exists = connection.execute(
                """
                SELECT id FROM private.oauth_investigations WHERE id = %s
                UNION ALL
                SELECT investigation_id AS id
                FROM private.oauth_api_guide_access
                WHERE investigation_id = %s
                LIMIT 1
                """,
                (investigation_id, investigation_id),
            ).fetchone()
            if exists is None:
                raise InvestigationNotFoundError

            total = connection.execute(
                "SELECT count(*) FROM private.oauth_guide_versions "
                "WHERE investigation_id = %s",
                (investigation_id,),
            ).fetchone()[0]
            rows = connection.execute(
                _GUIDE_PROJECTION
                + " WHERE g.investigation_id = %s"
                  " ORDER BY g.version_number DESC LIMIT %s OFFSET %s",
                (investigation_id, limit, offset),
            ).fetchall()

        versions = []
        for row in rows:
            item = self._metadata_item(row)
            versions.append({
                "guide_version_id": item["guide_version_id"],
                "version_number": item["version_number"],
                "schema_version": item["schema_version"],
                "guide_status": "published",
                "readiness_score": item["readiness_score"],
                "readiness_breakdown": item["readiness_breakdown"],
                "content_hash": item["content_hash"],
                "published_at": item["published_at"],
                "validated_at": item["validated_at"],
                "validation_report": item["validation_report"],
                "change_summary": item["change_summary"],
            })

        return {
            "investigation_id": str(investigation_id),
            "versions": versions,
            "pagination": {
                "limit": limit,
                "offset": offset,
                "total": total,
                "has_more": offset + len(versions) < total,
            },
        }

    def get_guide_version(self, guide_version_id: UUID) -> dict[str, Any]:
        with self._connection() as connection:
            connection.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            )
            if self._capability_hash is not None:
                set_capability_context(connection, self._capability_hash, "guide")
            self._verify_api_role(connection)
            row = connection.execute(
                _GUIDE_PROJECTION + " WHERE g.id = %s",
                (guide_version_id,),
            ).fetchone()
            if row is None:
                raise GuideVersionNotFoundError

        item = self._version_item(row)
        return {
            "investigation_id": item["investigation_id"],
            "guide_version_id": item["guide_version_id"],
            "source_run_id": item["source_run_id"],
            "version_number": item["version_number"],
            "schema_version": item["schema_version"],
            "guide_status": "published",
            "readiness_score": item["readiness_score"],
            "readiness_breakdown": item["readiness_breakdown"],
            "content_hash": item["content_hash"],
            "published_at": item["published_at"],
            "validated_at": item["validated_at"],
            "validation_report": item["validation_report"],
            "change_summary": item["change_summary"],
            # Return the persisted JSONB value unchanged; never rebuild it.
            "guide_json": item["guide_json"],
        }
