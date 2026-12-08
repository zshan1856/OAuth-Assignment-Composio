"""Worker-only configuration; never fall back to the API database credential."""

from dataclasses import dataclass
import math
import os


class WorkerConfigurationError(ValueError):
    """Raised when the worker's own configuration is incomplete or unsafe."""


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


def _bounded_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise WorkerConfigurationError(f"{name} must be an integer.") from None
    if isinstance(value, bool) or not minimum <= value <= maximum:
        raise WorkerConfigurationError(f"{name} is outside its allowed range.")
    return value


@dataclass(frozen=True, repr=False)
class WorkerSettings:
    database_url: str
    worker_id: str
    lease_duration_seconds: int
    poll_interval_seconds: float
    renewal_interval_seconds: float
    renewal_timeout_seconds: float

    @classmethod
    def from_environment(cls) -> "WorkerSettings":
        raw_database_url = os.environ.get("WORKER_DATABASE_URL")
        if not raw_database_url or not raw_database_url.strip():
            raise WorkerConfigurationError("Worker database configuration is required.")

        raw_worker_id = os.environ.get("WORKER_ID")
        if not raw_worker_id or not raw_worker_id.strip():
            raise WorkerConfigurationError("A stable worker identity is required.")

        lease_duration = _bounded_int("WORKER_LEASE_DURATION_SECONDS", 30, 30, 3600)
        poll_interval = _positive_float("WORKER_POLL_INTERVAL_SECONDS", 0.5)
        renewal_interval = _positive_float("WORKER_RENEWAL_INTERVAL_SECONDS", min(10.0, lease_duration / 3))
        renewal_timeout = _positive_float("WORKER_RENEWAL_TIMEOUT_SECONDS", min(3.0, renewal_interval / 2))
        if renewal_interval >= lease_duration or renewal_timeout >= renewal_interval:
            raise WorkerConfigurationError("Worker renewal timing must fit inside the lease duration.")

        return cls(
            database_url=raw_database_url.strip(),
            worker_id=raw_worker_id.strip(),
            lease_duration_seconds=lease_duration,
            poll_interval_seconds=poll_interval,
            renewal_interval_seconds=renewal_interval,
            renewal_timeout_seconds=renewal_timeout,
        )
