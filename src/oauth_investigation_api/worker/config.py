"""Worker-only configuration; never fall back to the API database credential."""

from dataclasses import dataclass
import os


class WorkerConfigurationError(ValueError):
    """Raised when the worker's own configuration is incomplete."""


@dataclass(frozen=True, repr=False)
class WorkerSettings:
    database_url: str

    @classmethod
    def from_environment(cls) -> "WorkerSettings":
        raw_database_url = os.environ.get("WORKER_DATABASE_URL")
        if not raw_database_url or not raw_database_url.strip():
            raise WorkerConfigurationError("Worker database configuration is required.")
        return cls(database_url=raw_database_url.strip())
