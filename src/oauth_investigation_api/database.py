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
    """Return whether a bounded probe authenticates as the dedicated oauth_api login.

    session_user is checked rather than trusting the DSN variable name or current_user:
    a privileged login that merely SET ROLE oauth_api must not pass readiness.
    Exceptions are converted at the health boundary into a generic 503 response.
    """
    options = f"-c statement_timeout={int(statement_timeout_ms)}"
    with connect(
        database_url,
        connect_timeout=connect_timeout_seconds,
        options=options,
        autocommit=True,
    ) as connection:
        row = connection.execute("SELECT session_user").fetchone()
    return row == ("oauth_api",)
