"""Worker-only configuration; never fall back to the API database credential."""

from dataclasses import dataclass
import math
import os
import re


class WorkerConfigurationError(ValueError):
    """Raised when the worker's own configuration is incomplete or unsafe."""


_WORKER_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _positive_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise WorkerConfigurationError(f"{name} must be a positive number.") from None
    if not math.isfinite(value) or value <= 0:
        raise WorkerConfigurationError(f"{name} must be a positive number.")
    return value


@dataclass(frozen=True, repr=False)
class WorkerSettings:
    database_url: str
    worker_id: str
    lease_duration_seconds: int
    poll_interval_seconds: float
    renewal_interval_seconds: float
    renewal_timeout_seconds: float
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

        poll_interval = _positive_float("WORKER_POLL_INTERVAL_SECONDS", 2.0)
        if not 0.1 <= poll_interval <= 60:
            raise WorkerConfigurationError("Worker poll interval must be between 0.1 and 60 seconds.")

        renewal_interval = _positive_float(
            "WORKER_RENEWAL_INTERVAL_SECONDS",
            min(10.0, lease_duration / 3),
        )
        renewal_timeout = _positive_float(
            "WORKER_RENEWAL_TIMEOUT_SECONDS",
            min(3.0, renewal_interval / 2),
        )
        if renewal_interval >= lease_duration or renewal_timeout >= renewal_interval:
            raise WorkerConfigurationError(
                "Worker renewal timing must fit inside the lease duration."
            )

        raw_composio_api_key = os.environ.get("COMPOSIO_API_KEY")
        composio_api_key = raw_composio_api_key.strip() if raw_composio_api_key else None
        if composio_api_key == "":
            composio_api_key = None
        if composio_api_key is not None and len(composio_api_key) > 4096:
            raise WorkerConfigurationError("COMPOSIO_API_KEY exceeds the supported length.")

        return cls(
            database_url=raw_database_url.strip(),
            worker_id=worker_id,
            lease_duration_seconds=lease_duration,
            poll_interval_seconds=poll_interval,
            renewal_interval_seconds=renewal_interval,
            renewal_timeout_seconds=renewal_timeout,
            composio_api_key=composio_api_key,
        )
