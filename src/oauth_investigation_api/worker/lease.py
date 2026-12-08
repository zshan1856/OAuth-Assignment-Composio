"""In-memory representation of a claimed investigation run lease.

The raw lease capability is sensitive. Keep it in worker process memory only;
never log it, broadcast it, or include it in diagnostic output.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True, repr=False)
class WorkerLease:
    """Immutable lease data returned by the database claim operation.

    Worker identity is owned by the worker repository/configuration. The
    capability is carried separately from public events and API responses.
    """

    run_id: UUID
    investigation_id: UUID
    run_number: int
    execution_mode: str
    lease_generation: int
    lease_expires_at: datetime
    lease_capability: str
