"""Read-only PostgreSQL projection for API 4 — latest run and stage progress."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg

from .capabilities import set_capability_context


STAGE_ORDER = (
    "application_resolution",
    "documentation_discovery",
    "managed_oauth_lookup",
    "evidence_extraction",
    "test_planning",
    "browser_execution",
    "guide_composition",
    "guide_validation",
    "guide_publication",
)


class InvestigationNotFoundError(Exception):
    """Raised when API 4 references an investigation that does not exist."""


class Api4Repository:
    """Read the latest run without selecting worker-owned or lease-protected columns."""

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

    def get_latest_run(self, investigation_id: UUID) -> dict[str, Any]:
        """Return the frozen API 4 response projection for an existing investigation."""
        options = f"-c statement_timeout={int(self._statement_timeout_ms)}"
        with self._connect(
            self._database_url,
            connect_timeout=self._connect_timeout_seconds,
            options=options,
        ) as connection:
            if self._capability_hash is not None:
                set_capability_context(connection, self._capability_hash, "workspace")
            # Check the authenticated login, not current_user/SET ROLE.
            role = connection.execute("SELECT session_user").fetchone()
            if role != ("oauth_api",):
                raise psycopg.OperationalError(
                    "API database connection must authenticate as oauth_api."
                )

            exists = connection.execute(
                "SELECT id FROM private.oauth_investigations WHERE id = %s",
                (investigation_id,),
            ).fetchone()
            if exists is None:
                raise InvestigationNotFoundError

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

            if run is None:
                return {
                    "investigation_id": str(investigation_id),
                    "latest_run": None,
                    "stage_progress": [],
                }

            run_id, run_number, execution_mode, status, started_at, completed_at, last_event_sequence = run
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
        ordered_progress = [
            latest_by_stage[stage_name]
            for stage_name in STAGE_ORDER
            if stage_name in latest_by_stage
        ]
        current_stage = next(
            (
                stage["stage_name"]
                for stage in ordered_progress
                if stage["started_at"] is not None and stage["status"] is None
            ),
            None,
        )

        return {
            "investigation_id": str(investigation_id),
            "latest_run": {
                "run_id": str(run_id),
                "run_number": run_number,
                "execution_mode": execution_mode,
                "status": status,
                "started_at": started_at,
                "completed_at": completed_at,
                "last_event_sequence": last_event_sequence,
                "current_stage": current_stage,
            },
            "stage_progress": ordered_progress,
        }
