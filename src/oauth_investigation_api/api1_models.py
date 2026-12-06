"""Strict request model for API 1 application creation.

This module validates the approved request fields and performs syntax-only
application-input classification. It does not resolve DNS, fetch URLs, access
PostgreSQL, or create runs.
"""

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .api1_input_classification import (
    ApplicationInputClassification,
    classify_application_input,
)


class InvestigationCreateRequest(BaseModel):
    """Approved API 1 JSON request body."""

    model_config = ConfigDict(extra="forbid", strict=True)

    application_input: str = Field(min_length=1, max_length=2_048)
    scenario_description: str | None = Field(default=None, max_length=4_000)

    @field_validator("application_input")
    @classmethod
    def application_input_must_be_valid_and_not_blank(cls, value: str) -> str:
        # Classification trims only its parsing copy; the original value is
        # returned unchanged for submitted_input traceability.
        classify_application_input(value)
        return value

    @property
    def application_input_classification(self) -> ApplicationInputClassification:
        """Return the syntax-only name/URL classification for downstream use."""
        return classify_application_input(self.application_input)
