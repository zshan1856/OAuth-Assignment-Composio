"""Environment-backed API settings. Secret values are never included in repr/log output."""

from dataclasses import dataclass
import os


@dataclass(frozen=True, repr=False)
class ApiSettings:
    database_url: str | None
    database_connect_timeout_seconds: int = 3
    database_statement_timeout_ms: int = 2_000

    @classmethod
    def from_environment(cls) -> "ApiSettings":
        raw_database_url = os.environ.get("DATABASE_URL")
        database_url = raw_database_url.strip() if raw_database_url and raw_database_url.strip() else None
        return cls(database_url=database_url)
