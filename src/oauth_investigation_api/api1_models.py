"""Strict request model for API 1 application creation.

This module validates only the approved request fields. It deliberately does not
resolve application identity, fetch URLs, access PostgreSQL, or create runs.
"""

from pydantic import BaseModel, ConfigDict, Field, field_validator


class InvestigationCreateRequest(BaseModel):
    """Approved API 1 JSON request body."""

    model_config = ConfigDict(extra="forbid", strict=True)

    application_input: str = Field(min_length=1, max_length=2_048)
    scenario_description: str | None = Field(default=None, max_length=4_000)

    @field_validator("application_input")
    @classmethod
    def application_input_must_not_be_blank(cls, value: str) -> str:
        # Validate using trimmed content but preserve the exact submitted value
        # for submitted_input traceability and subsequent URL/name classification.
        if not value.strip():
            raise ValueError("application_input must not be blank")
        return value
