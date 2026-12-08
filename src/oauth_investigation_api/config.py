"""Environment-backed API settings. Secret values are never included in repr/log output."""

from dataclasses import dataclass
import os


@dataclass(frozen=True, repr=False)
class ApiSettings:
    database_url: str | None
    database_connect_timeout_seconds: int = 3
    database_statement_timeout_ms: int = 2_000
    cursor_signing_key: str | None = None

    @classmethod
    def from_environment(cls) -> "ApiSettings":
        raw_database_url = os.environ.get("DATABASE_URL")
        database_url = (
            raw_database_url.strip()
            if raw_database_url and raw_database_url.strip()
            else None
        )
        raw_cursor_key = os.environ.get("OAUTH_CURSOR_SIGNING_KEY")
        cursor_signing_key = (
            raw_cursor_key.strip()
            if raw_cursor_key and raw_cursor_key.strip()
            else None
        )
        return cls(
            database_url=database_url,
            cursor_signing_key=cursor_signing_key,
        )
