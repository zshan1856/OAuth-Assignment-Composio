"""Strict public request models for API 9 — review response."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictStr, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ReviewCompletionInput(StrictModel):
    submitted_inputs: dict[StrictStr, StrictStr]
    resolution_summary: StrictStr

    @field_validator("resolution_summary")
    @classmethod
    def require_non_empty_summary(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("resolution_summary must not be empty")
        return value


class ReviewResponseRequest(StrictModel):
    action: Literal["complete", "dismiss"]
    # No default: the response property is required even for dismissal,
    # where its explicit value must be JSON null.
    response: ReviewCompletionInput | None

    @model_validator(mode="after")
    def enforce_action_response_pair(self):
        if self.action == "complete" and self.response is None:
            raise ValueError("complete requires a response object")
        if self.action == "dismiss" and self.response is not None:
            raise ValueError("dismiss requires response=null")
        return self
