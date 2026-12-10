"""Strict request model for API 1 application creation.

The public request requires both a product name and its claimed official
homepage. URL validation is syntax-only here; DNS preflight and independent
identity verification remain separate trust boundaries.
"""

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .api1_input_classification import (
    ApplicationInputClassification,
    classify_application_input,
)


class InvestigationCreateRequest(BaseModel):
    """API 1 application-submission request body v2."""

    model_config = ConfigDict(extra="forbid", strict=True)

    application_name: str = Field(min_length=1, max_length=2_048)
    official_website_url: str = Field(min_length=1, max_length=2_048)
    scenario_description: str | None = Field(default=None, max_length=4_000)

    @field_validator("application_name")
    @classmethod
    def application_name_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("application_name must not be blank")
        # Preserve the exact submitted value for traceability.
        return value

    @field_validator("official_website_url")
    @classmethod
    def official_website_url_must_be_valid_https(cls, value: str) -> str:
        classification = classify_application_input(value)
        if classification.kind != "url":
            raise ValueError("official_website_url must be an explicit HTTPS URL")
        return value

    @property
    def official_website_url_classification(self) -> ApplicationInputClassification:
        """Return the syntax-only normalized homepage URL for downstream use."""
        classification = classify_application_input(self.official_website_url)
        if classification.kind != "url" or not classification.normalized_url:
            raise ValueError("official_website_url must be an explicit HTTPS URL")
        return classification
