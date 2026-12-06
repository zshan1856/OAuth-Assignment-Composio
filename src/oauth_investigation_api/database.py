"""Small, read-only PostgreSQL readiness probe for API 11."""

from collections.abc import Callable

import psycopg


def check_database_connection(
    database_url: str,
    *,
    connect_timeout_seconds: int = 3,
    statement_timeout_ms: int = 2_000,
    connect: Callable[..., psycopg.Connection] = psycopg.connect,
) -> bool:
    """Return whether a bounded, read-only SELECT 1 succeeds.

    The caller is responsible for ensuring the DSN belongs to the oauth_api role.
    Exceptions are intentionally allowed to propagate to the health boundary, where
    they are converted into a generic service_unavailable response without logging
    DSNs or driver exception text.
    """
    options = f"-c statement_timeout={int(statement_timeout_ms)}"
    with connect(
        database_url,
        connect_timeout=connect_timeout_seconds,
        options=options,
        autocommit=True,
    ) as connection:
        row = connection.execute("SELECT 1").fetchone()
    return row == (1,)
