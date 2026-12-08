"""Lease-fenced database primitives for the OAuth worker.

The raw lease capability exists only in this process and is excluded from repr.
This module deliberately does not implement stage orchestration or network I/O.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
import re
from typing import Any, Callable, Iterator
from uuid import UUID

import psycopg


MIN_LEASE_SECONDS = 30
MAX_LEASE_SECONDS = 3600
DEFAULT_CONNECT_TIMEOUT_SECONDS = 3
_CAPABILITY_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class WorkerLeaseProtocolError(RuntimeError):
    """The database returned a value that violates the frozen lease contract."""


@dataclass(frozen=True)
class WorkerLease:
    """In-memory lease capability; never serialize or log this object."""

    run_id: UUID
    investigation_id: UUID
    run_number: int
    execution_mode: str
    lease_generation: int
    lease_expires_at: datetime
    lease_capability: str = field(repr=False, compare=False)


@dataclass(frozen=True)
class LeaseHeartbeat:
    heartbeat_at: datetime
    lease_expires_at: datetime


class WorkerLeaseRepository:
    """Calls only the two existing worker lease functions.

    The supplied DSN must authenticate directly as oauth_worker. No API DSN,
    service_role credential, SET ROLE escalation, or privileged owner is used.
    """

    def __init__(
        self,
        database_url: str,
        worker_id: str,
        *,
        lease_duration_seconds: int = 300,
        connect: Callable[..., Any] = psycopg.connect,
        connect_timeout_seconds: int = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    ) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("A worker database URL is required.")
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("A stable worker ID is required.")
        if (
            isinstance(lease_duration_seconds, bool)
            or not isinstance(lease_duration_seconds, int)
            or not MIN_LEASE_SECONDS <= lease_duration_seconds <= MAX_LEASE_SECONDS
        ):
            raise ValueError("Lease duration must be between 30 and 3600 seconds.")
        if (
            isinstance(connect_timeout_seconds, bool)
            or not isinstance(connect_timeout_seconds, int)
            or connect_timeout_seconds < 1
            or connect_timeout_seconds > 15
        ):
            raise ValueError("Database connect timeout is outside the safe bound.")

        self._database_url = database_url.strip()
        self.worker_id = worker_id.strip()
        self.lease_duration_seconds = lease_duration_seconds
        self._connect = connect
        self._connect_timeout_seconds = connect_timeout_seconds

    def claim_next(self) -> WorkerLease | None:
        """Atomically claim one eligible run, or return None when the queue is empty."""
        with self._connect(
            self._database_url,
            connect_timeout=self._connect_timeout_seconds,
        ) as connection:
            row = connection.execute(
                """
                SELECT run_id, investigation_id, run_number, execution_mode,
                       lease_generation, lease_expires_at, lease_capability
                FROM private.oauth_claim_next_run(%s, %s)
                """,
                (self.worker_id, self.lease_duration_seconds),
            ).fetchone()

        if row is None:
            return None
        if not isinstance(row, (tuple, list)) or len(row) != 7:
            raise WorkerLeaseProtocolError("The worker claim response is invalid.")

        run_id, investigation_id, run_number, execution_mode, generation, expires_at, capability = row
        try:
            parsed_run_id = UUID(str(run_id))
            parsed_investigation_id = UUID(str(investigation_id))
        except (TypeError, ValueError, AttributeError):
            raise WorkerLeaseProtocolError("The worker claim response is invalid.") from None

        if (
            isinstance(run_number, bool)
            or not isinstance(run_number, int)
            or run_number < 1
            or execution_mode not in {"initial", "resume", "retry"}
            or isinstance(generation, bool)
            or not isinstance(generation, int)
            or generation < 1
            or not isinstance(expires_at, datetime)
            or expires_at.tzinfo is None
            or not isinstance(capability, str)
            or not _CAPABILITY_PATTERN.fullmatch(capability)
        ):
            raise WorkerLeaseProtocolError("The worker claim response is invalid.")

        return WorkerLease(
            run_id=parsed_run_id,
            investigation_id=parsed_investigation_id,
            run_number=run_number,
            execution_mode=execution_mode,
            lease_generation=generation,
            lease_expires_at=expires_at,
            lease_capability=capability,
        )

    def renew(self, lease: WorkerLease) -> LeaseHeartbeat:
        """Renew only the exact current lease; stale/expired errors propagate to caller."""
        if not isinstance(lease, WorkerLease):
            raise TypeError("A valid in-memory worker lease is required.")
        if not _CAPABILITY_PATTERN.fullmatch(lease.lease_capability):
            raise WorkerLeaseProtocolError("The worker lease is invalid.")

        with self._connect(
            self._database_url,
            connect_timeout=self._connect_timeout_seconds,
        ) as connection:
            row = connection.execute(
                """
                SELECT heartbeat_at, lease_expires_at
                FROM private.oauth_renew_run_lease(%s, %s, %s, %s, %s)
                """,
                (
                    lease.run_id,
                    self.worker_id,
                    lease.lease_generation,
                    lease.lease_capability,
                    self.lease_duration_seconds,
                ),
            ).fetchone()

        if (
            not isinstance(row, (tuple, list))
            or len(row) != 2
            or not isinstance(row[0], datetime)
            or not isinstance(row[1], datetime)
            or row[0].tzinfo is None
            or row[1].tzinfo is None
        ):
            raise WorkerLeaseProtocolError("The worker renewal response is invalid.")
        return LeaseHeartbeat(heartbeat_at=row[0], lease_expires_at=row[1])

    @contextmanager
    def fenced_transaction(self, lease: WorkerLease) -> Iterator[Any]:
        """Open a short DB transaction with the exact lease in transaction-local GUCs.

        Never hold this transaction open during DNS, HTTP, browser, provider, or AI
        work. The database RLS policies independently compare these values with the
        current run row. The GUCs are context, not authority by themselves.
        """
        if not isinstance(lease, WorkerLease):
            raise TypeError("A valid in-memory worker lease is required.")
        if not _CAPABILITY_PATTERN.fullmatch(lease.lease_capability):
            raise WorkerLeaseProtocolError("The worker lease is invalid.")

        with self._connect(
            self._database_url,
            connect_timeout=self._connect_timeout_seconds,
        ) as connection:
            connection.execute(
                """
                SELECT
                  set_config('oauth.run_id', %s, true),
                  set_config('oauth.worker_id', %s, true),
                  set_config('oauth.lease_generation', %s, true),
                  set_config('oauth.lease_capability', %s, true)
                """,
                (
                    str(lease.run_id),
                    self.worker_id,
                    str(lease.lease_generation),
                    lease.lease_capability,
                ),
            )

            # Lock the authoritative run row for the lifetime of this short
            # transaction. The row lock prevents oauth_claim_next_run from
            # reclaiming/reassigning the run while protected writes are in flight.
            # Use clock_timestamp(), not now(), because now() is fixed at
            # transaction start and can remain apparently valid after expiry.
            row = connection.execute(
                """
                SELECT id
                FROM private.oauth_investigation_runs
                WHERE id = %s
                  AND lease_expires_at > clock_timestamp()
                FOR SHARE
                """,
                (lease.run_id,),
            ).fetchone()
            if row is None or not isinstance(row, (tuple, list)) or len(row) != 1:
                raise WorkerLeaseProtocolError(
                    "The worker lease is no longer valid for protected writes."
                )

            yield connection
