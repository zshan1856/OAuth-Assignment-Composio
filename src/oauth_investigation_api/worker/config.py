"""Worker-only configuration; never fall back to the API database credential."""

from dataclasses import dataclass
import os
import re


class WorkerConfigurationError(ValueError):
    """Raised when the worker's own configuration is incomplete."""


_WORKER_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


@dataclass(frozen=True, repr=False)
class WorkerSettings:
    database_url: str
    worker_id: str
    lease_duration_seconds: int = 300
    poll_interval_seconds: float = 2.0
    composio_api_key: str | None = None

    @classmethod
    def from_environment(cls) -> "WorkerSettings":
        raw_database_url = os.environ.get("WORKER_DATABASE_URL")
        if not raw_database_url or not raw_database_url.strip():
            raise WorkerConfigurationError("Worker database configuration is required.")

        worker_id = os.environ.get("WORKER_ID", "").strip()
        if not _WORKER_ID_PATTERN.fullmatch(worker_id):
            raise WorkerConfigurationError(
                "A stable WORKER_ID of 1-128 safe characters is required."
            )

        raw_lease = os.environ.get("WORKER_LEASE_DURATION_SECONDS", "300")
        try:
            lease_duration = int(raw_lease)
        except (TypeError, ValueError):
            raise WorkerConfigurationError("Worker lease duration must be an integer.") from None
        if not 30 <= lease_duration <= 3600:
            raise WorkerConfigurationError("Worker lease duration must be between 30 and 3600 seconds.")

        raw_poll = os.environ.get("WORKER_POLL_INTERVAL_SECONDS", "2")
        try:
            poll_interval = float(raw_poll)
        except (TypeError, ValueError):
            raise WorkerConfigurationError("Worker poll interval must be numeric.") from None
        if not 0.1 <= poll_interval <= 60:
            raise WorkerConfigurationError("Worker poll interval must be between 0.1 and 60 seconds.")

        return cls(
            database_url=raw_database_url.strip(),
            worker_id=worker_id,
            lease_duration_seconds=lease_duration,
            poll_interval_seconds=poll_interval,
            composio_api_key=(os.environ.get("COMPOSIO_API_KEY", "").strip() or None),
        )
