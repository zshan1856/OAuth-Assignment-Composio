"""Read-only PostgreSQL projection for API 3 — investigation detail."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg

from .capabilities import set_capability_context

from .api4_repository import STAGE_ORDER


class InvestigationNotFoundError(Exception):
    """Raised when API 3 references an investigation that does not exist."""


class Api3Repository:
    """Build the frozen detail response from existing tables and the narrow review view."""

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
            raise ValueError("Workspace capability hash must be 32 bytes.")
        self._capability_hash = capability_hash

    def get_investigation(self, investigation_id: UUID) -> dict[str, Any]:
        options = f"-c statement_timeout={int(self._statement_timeout_ms)}"
        with self._connect(
            self._database_url,
            connect_timeout=self._connect_timeout_seconds,
            options=options,
        ) as connection:
            connection.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            )
            if self._capability_hash is not None:
                set_capability_context(connection, self._capability_hash, "workspace")
            role = connection.execute("SELECT session_user").fetchone()
            if role != ("oauth_api",):
                raise psycopg.OperationalError(
                    "API database connection must authenticate as oauth_api."
                )

            investigation = connection.execute(
                """
                SELECT i.id, i.application_id, i.submitted_input, i.submitted_url,
                       i.scenario_input, i.created_at, i.updated_at,
                       a.canonical_name, a.normalized_name, a.canonical_domain,
                       a.website_url, a.developer_url, a.composio_toolkit_slug
                FROM private.oauth_investigations AS i
                LEFT JOIN private.oauth_applications AS a
                  ON a.id = i.application_id
                WHERE i.id = %s
                """,
                (investigation_id,),
            ).fetchone()
            if investigation is None:
                raise InvestigationNotFoundError

            (
                _id, application_id, submitted_input, submitted_url,
                scenario_input, created_at, updated_at,
                canonical_name, normalized_name, canonical_domain,
                website_url, developer_url, composio_toolkit_slug,
            ) = investigation

            run = connection.execute(
                """
                SELECT id, run_number, execution_mode, status,
                       started_at, completed_at, last_event_sequence
                FROM private.oauth_investigation_runs
                WHERE investigation_id = %s
                ORDER BY run_number DESC
                LIMIT 1
                """,
                (investigation_id,),
            ).fetchone()

            latest_run = None
            stage_progress: list[dict[str, Any]] = []
            pending_reviews: list[dict[str, Any]] = []
            investigation_status = None

            if run is not None:
                (
                    run_id, run_number, execution_mode, run_status,
                    started_at, completed_at, last_event_sequence,
                ) = run
                investigation_status = run_status

                stage_rows = connection.execute(
                    """
                    SELECT DISTINCT ON (stage_name)
                           stage_name, attempt_number, status, started_at, completed_at
                    FROM private.oauth_investigation_stage_runs
                    WHERE run_id = %s
                    ORDER BY stage_name, attempt_number DESC
                    """,
                    (run_id,),
                ).fetchall()
                latest_by_stage = {
                    row[0]: {
                        "stage_name": row[0],
                        "attempt_number": row[1],
                        "status": row[2],
                        "started_at": row[3],
                        "completed_at": row[4],
                    }
                    for row in stage_rows
                }
                stage_progress = [
                    latest_by_stage[name]
                    for name in STAGE_ORDER
                    if name in latest_by_stage
                ]
                current_stage = next(
                    (
                        stage["stage_name"]
                        for stage in stage_progress
                        if stage["started_at"] is not None and stage["status"] is None
                    ),
                    None,
                )
                latest_run = {
                    "run_id": str(run_id),
                    "run_number": run_number,
                    "execution_mode": execution_mode,
                    "status": run_status,
                    "started_at": started_at,
                    "completed_at": completed_at,
                    "last_event_sequence": last_event_sequence,
                    "current_stage": current_stage,
                }

                review_rows = connection.execute(
                    """
                    SELECT
                        review->>'review_id',
                        review->>'review_type',
                        review->>'title',
                        review->>'prompt',
                        review#>>'{context,reason_code}',
                        review#>>'{context,requested_action}',
                        COALESCE(review#>'{required_input,inputs}', '[]'::jsonb),
                        review#>>'{context,blocking_scope}',
                        review#>>'{context,can_continue_without_resolution}',
                        review->>'created_at'
                    FROM (
                        SELECT item AS review
                        FROM private.oauth_investigation_run_review_state AS v
                        CROSS JOIN LATERAL jsonb_array_elements(
                            COALESCE(v.review_state->'reviews', '[]'::jsonb)
                        ) AS entries(item)
                        WHERE v.run_id = %s
                          AND item->>'status' = 'pending'
                        UNION ALL
                        SELECT item AS review
                        FROM private.oauth_investigation_stage_runs AS s
                        CROSS JOIN LATERAL jsonb_array_elements(
                            COALESCE(s.review_state->'reviews', '[]'::jsonb)
                        ) AS entries(item)
                        WHERE s.run_id = %s
                          AND item->>'status' = 'pending'
                    ) AS pending
                    ORDER BY (review->>'created_at')::timestamptz ASC NULLS LAST,
                             review->>'review_id' ASC
                    """,
                    (run_id, run_id),
                ).fetchall()
                pending_reviews = [
                    {
                        "review_id": row[0],
                        "review_type": row[1],
                        "title": row[2],
                        "description": row[3],
                        "reason_code": row[4],
                        "requested_action": row[5],
                        "required_inputs": row[6],
                        "blocking_scope": row[7],
                        "can_continue_without_resolution": (
                            None if row[8] is None else row[8].lower() == "true"
                        ),
                        "created_at": row[9],
                    }
                    for row in review_rows
                ]

            guide = connection.execute(
                """
                SELECT id, version_number, published_at
                FROM private.oauth_guide_versions
                WHERE investigation_id = %s
                ORDER BY version_number DESC
                LIMIT 1
                """,
                (investigation_id,),
            ).fetchone()

        application = None
        if application_id is not None:
            application = {
                "canonical_name": canonical_name,
                "normalized_name": normalized_name,
                "canonical_domain": canonical_domain,
                "website_url": website_url,
                "developer_url": developer_url,
                "composio_toolkit_slug": composio_toolkit_slug,
            }

        published_guide = None
        if guide is not None:
            published_guide = {
                "guide_version_id": str(guide[0]),
                "version_number": guide[1],
                "published_at": guide[2],
            }

        return {
            "investigation_id": str(investigation_id),
            "application_id": None if application_id is None else str(application_id),
            "submitted_input": submitted_input,
            "submitted_url": submitted_url,
            "scenario_input": scenario_input,
            "created_at": created_at,
            "updated_at": updated_at,
            "application": application,
            "investigation_status": investigation_status,
            "latest_run": latest_run,
            "stage_progress": stage_progress,
            "pending_reviews": pending_reviews,
            "published_guide": published_guide,
        }
