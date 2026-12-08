"""Read-only PostgreSQL repository for API 5 run event history."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg

from .capabilities import set_capability_context

from .api5_projection import EventProjectionError, project_event


class RunNotFoundError(Exception):
    """Raised when API 5 references a run that does not exist."""


class Api5Repository:
    """Read explicit persisted event columns and project them through API 5 redaction."""

    EVENT_COLUMNS = (
        "event_id, event_version, event_type, event_timestamp, run_id, trace_id, "
        "stage_run_id, parent_event_id, sequence_number, producer, payload, "
        "artifact_refs, error, metadata"
    )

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

    def get_run_events(
        self,
        run_id: UUID,
        *,
        after_sequence: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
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
            exists = connection.execute(
                "SELECT id FROM private.oauth_investigation_runs WHERE id = %s",
                (run_id,),
            ).fetchone()
            if exists is None:
                raise RunNotFoundError
            sql = (
                f"SELECT {self.EVENT_COLUMNS} "
                "FROM private.oauth_investigation_events "
                "WHERE run_id = %s AND sequence_number > %s "
                "ORDER BY sequence_number ASC LIMIT %s"
            )
            # PostgreSQL sequence_number is bigint. A larger non-negative cursor
            # is valid but cannot match any persisted sequence, so return an empty page.
            if after_sequence > 9_223_372_036_854_775_807:
                rows = []
            else:
                rows = connection.execute(
                    sql, (run_id, after_sequence, limit + 1)
                ).fetchall()

        has_more = len(rows) > limit
        page_rows = rows[:limit]
        events = []
        for row in page_rows:
            stored = dict(zip(
                (
                    "event_id", "event_version", "event_type", "event_timestamp",
                    "run_id", "trace_id", "stage_run_id", "parent_event_id",
                    "sequence_number", "producer", "payload", "artifact_refs",
                    "error", "metadata",
                ),
                row,
                strict=True,
            ))
            events.append(project_event(stored))
        last_sequence = (
            events[-1]["sequence_number"] if events else after_sequence
        )
        return {
            "run_id": str(run_id),
            "events": events,
            "pagination": {
                "after_sequence": after_sequence,
                "limit": limit,
                "last_sequence_number": last_sequence,
                "has_more": has_more,
            },
        }
