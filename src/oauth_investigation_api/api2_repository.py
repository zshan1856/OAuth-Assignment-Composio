"""Read-only PostgreSQL projection for API 2 — investigation list."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg

from .errors import ApiError

from .api2_cursor import decode_cursor, encode_cursor
from .capabilities import set_capability_context


class Api2Repository:
    """Build the frozen list response using only columns granted to oauth_api."""

    def __init__(
        self,
        database_url: str,
        *,
        cursor_signing_key: bytes,
        connect: Callable[..., Any] = psycopg.connect,
        connect_timeout_seconds: int = 3,
        statement_timeout_ms: int = 5_000,
        capability_hash: bytes | None = None,
    ) -> None:
        self._database_url = database_url
        self._cursor_signing_key = cursor_signing_key
        self._connect = connect
        self._connect_timeout_seconds = connect_timeout_seconds
        self._statement_timeout_ms = statement_timeout_ms
        if capability_hash is not None and len(capability_hash) != 32:
            raise ValueError("Workspace capability hash must be 32 bytes.")
        self._capability_hash = capability_hash

    def list_investigations(
        self,
        *,
        status: str | None = None,
        query: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Return investigations in stable newest-first order with optional keyset paging."""
        cursor_tuple = (
            None
            if cursor is None
            else decode_cursor(
                cursor, self._cursor_signing_key, self._capability_hash,
                {"status": status, "q": query},
            )
        )
        clauses: list[str] = []
        parameters: list[Any] = []
        if status is not None:
            clauses.append("latest_run.status = %s")
            parameters.append(status)
        if query is not None:
            # strpos treats %, _ and backslashes as ordinary literal characters.
            clauses.append(
                "("
                "strpos(lower(coalesce(i.submitted_input, '')), lower(%s)) > 0 "
                "OR strpos(lower(coalesce(a.canonical_name, '')), lower(%s)) > 0 "
                "OR strpos(lower(coalesce(a.canonical_domain, '')), lower(%s)) > 0"
                ")"
            )
            parameters.extend((query, query, query))
        if cursor_tuple is not None:
            clauses.append("(i.created_at, i.id) < (%s, %s)")
            parameters.extend(cursor_tuple)

        sql = """
            SELECT
                i.id,
                i.application_id,
                i.created_at,
                a.canonical_name,
                a.canonical_domain,
                a.website_url,
                latest_run.id,
                latest_run.run_number,
                latest_run.status,
                latest_guide.id,
                latest_guide.version_number,
                latest_guide.published_at
            FROM private.oauth_investigations AS i
            LEFT JOIN private.oauth_applications AS a
              ON a.id = i.application_id
            LEFT JOIN LATERAL (
                SELECT r.id, r.run_number, r.status
                FROM private.oauth_investigation_runs AS r
                WHERE r.investigation_id = i.id
                ORDER BY r.run_number DESC
                LIMIT 1
            ) AS latest_run ON TRUE
            LEFT JOIN LATERAL (
                SELECT g.id, g.version_number, g.published_at
                FROM private.oauth_guide_versions AS g
                WHERE g.investigation_id = i.id
                  AND g.published_at IS NOT NULL
                ORDER BY g.version_number DESC
                LIMIT 1
            ) AS latest_guide ON TRUE
        """
        if clauses:
            sql += "\nWHERE " + "\n  AND ".join(clauses)
        sql += "\nORDER BY i.created_at DESC, i.id DESC"
        if limit is not None:
            sql += "\nLIMIT %s"
            parameters.append(limit + 1)

        options = f"-c statement_timeout={int(self._statement_timeout_ms)}"
        with self._connect(
            self._database_url,
            connect_timeout=self._connect_timeout_seconds,
            options=options,
        ) as connection:
            connection.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            )
            role = connection.execute("SELECT session_user").fetchone()
            if role != ("oauth_api",):
                raise psycopg.OperationalError(
                    "API database connection must authenticate as oauth_api."
                )
            if self._capability_hash is not None:
                set_capability_context(connection, self._capability_hash, "workspace")
                if connection.execute(
                    "SELECT is_guide_token FROM private.oauth_api_reject_guide_token LIMIT 1"
                ).fetchone() is not None:
                    raise ApiError(
                        status_code=404,
                        code="investigation_not_found",
                        message="Investigation not found.",
                        retryable=False,
                    )
            rows = connection.execute(sql, tuple(parameters)).fetchall()

        has_more = limit is not None and len(rows) > limit
        page_rows = rows[:limit] if limit is not None else rows
        items: list[dict[str, Any]] = []
        for row in page_rows:
            (
                investigation_id,
                application_id,
                created_at,
                canonical_name,
                canonical_domain,
                website_url,
                run_id,
                run_number,
                run_status,
                guide_id,
                guide_version,
                guide_published_at,
            ) = row
            application = None
            if application_id is not None:
                application = {
                    "canonical_name": canonical_name,
                    "canonical_domain": canonical_domain,
                    "website_url": website_url,
                }
            latest_run = None
            if run_id is not None:
                latest_run = {
                    "run_id": str(run_id),
                    "run_number": run_number,
                    "status": run_status,
                }
            published_guide = None
            if guide_id is not None:
                published_guide = {
                    "guide_version_id": str(guide_id),
                    "version_number": guide_version,
                    "published_at": guide_published_at,
                }
            items.append(
                {
                    "investigation_id": str(investigation_id),
                    "application_id": (
                        None if application_id is None else str(application_id)
                    ),
                    "application": application,
                    "investigation_status": run_status,
                    "created_at": created_at,
                    "latest_run": latest_run,
                    "published_guide": published_guide,
                }
            )

        next_cursor = None
        if has_more and page_rows:
            last_row = page_rows[-1]
            next_cursor = encode_cursor(
                last_row[2],
                last_row[0],
                self._cursor_signing_key,
                self._capability_hash,
                {"status": status, "q": query},
            )
        return {
            "items": items,
            "pagination": {
                "limit": limit,
                "next_cursor": next_cursor,
                "has_more": next_cursor is not None,
            },
        }
