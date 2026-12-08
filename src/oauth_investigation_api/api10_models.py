"""Strict request and response contracts for API 10 — explicit resume/retry."""

from typing import Literal
from pydantic import BaseModel, ConfigDict


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    execution_mode: Literal["resume", "retry"]


class RunAcceptedResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    investigation_id: str
    run_id: str
    run_number: int
    execution_mode: Literal["resume", "retry"]
    status: Literal["queued"]
    created_at: str
