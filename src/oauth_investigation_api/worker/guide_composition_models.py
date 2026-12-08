"""Guide output models and deterministic composition boundary for Phase 2.7.2.

The frozen JSON Schema is the single source of truth. Models are generated from
that artifact at import time so field names, requiredness, enums, nullability,
formats and intentionally open nested objects cannot drift independently.

This module does not call an LLM, persist Stage 7 output, or publish a guide.
"""
from __future__ import annotations

import json
import hashlib
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Annotated, Literal, Union
from uuid import UUID

from pydantic import (
    AnyUrl,
    BaseModel,
    ConfigDict,
    Field,
    create_model,
)
from pydantic.fields import FieldInfo


SCHEMA_PATH = (
    Path(__file__).resolve().parents[1]
    / "schemas"
    / "oauth-guide-1.0.schema.json"
)

# The LLM drafts explanatory/instructional content. Identity, normalized
# evidence, test outcomes, readiness and publication metadata are assembled
# by trusted backend code and must never be accepted from the model.
COMPOSER_OWNED_FIELDS = (
    "overview",
    "estimates",
    "prerequisites",
    "oauth_configuration",
    "setup_steps",
    "approval",
    "blockers",
    "agent_vs_human",
    "limitations",
)
BACKEND_OWNED_FIELDS = (
    "schema_version",
    "application",
    "scenario",
    "managed_auth",
    "readiness",
    "testing",
    "sources",
    "evidence_summary",
    "metadata",
)


def load_guide_schema() -> dict[str, Any]:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    if schema.get("type") != "object" or schema.get("additionalProperties") is not False:
        raise RuntimeError("Frozen Guide JSON Schema root must be a closed object")
    expected = set(COMPOSER_OWNED_FIELDS) | set(BACKEND_OWNED_FIELDS)
    if set(schema.get("properties", {})) != expected:
        raise RuntimeError("Frozen Guide JSON Schema root properties changed")
    if set(schema.get("required", [])) != expected:
        raise RuntimeError("Frozen Guide JSON Schema required fields changed")
    applicability = (
        schema["properties"]["evidence_summary"]["items"]["properties"]["applicability"]
    )
    if applicability != {"type": "object"}:
        raise RuntimeError("evidence_summary[].applicability must remain an open object")
    return schema


def _safe_name(value: str) -> str:
    return "".join(part.capitalize() for part in value.replace("-", "_").split("_")) or "Value"


def _schema_type(schema: dict[str, Any], cache: dict[int, Any]) -> Any:
    if not schema:
        return Any

    if "const" in schema:
        return Literal.__getitem__(schema["const"])

    if "enum" in schema:
        values = schema["enum"]
        return Literal.__getitem__(tuple(values))

    if "anyOf" in schema:
        members = [_schema_type(item, cache) for item in schema["anyOf"]]
        return Union.__getitem__(tuple(members))

    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        members = [_schema_type({**schema, "type": item}, cache) for item in schema_type]
        return Union.__getitem__(tuple(members))
    if schema_type == "null":
        return type(None)
    if schema_type == "string":
        fmt = schema.get("format")
        if fmt == "uuid":
            return UUID
        if fmt == "date-time":
            return datetime
        if fmt == "uri":
            return AnyUrl
        if "enum" in schema:
            return Literal.__getitem__(tuple(schema["enum"]))
        return str
    if schema_type == "integer":
        base: Any = int
        constraints = {}
        if "minimum" in schema:
            constraints["ge"] = schema["minimum"]
        if "maximum" in schema:
            constraints["le"] = schema["maximum"]
        return Annotated[base, Field(**constraints)] if constraints else base
    if schema_type == "number":
        constraints = {}
        if "minimum" in schema:
            constraints["ge"] = schema["minimum"]
        if "maximum" in schema:
            constraints["le"] = schema["maximum"]
        return Annotated[float, Field(**constraints)] if constraints else float
    if schema_type == "boolean":
        return bool
    if schema_type == "array":
        return list[_schema_type(schema.get("items", {}), cache)]
    if schema_type == "object":
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            # This intentionally preserves open objects such as applicability.
            return dict[str, Any]
        marker = id(schema)
        if marker in cache:
            return cache[marker]
        required = set(schema.get("required", []))
        extra = "forbid" if schema.get("additionalProperties") is False else "allow"
        fingerprint = hashlib.sha1(json.dumps(schema, sort_keys=True).encode("utf-8")).hexdigest()[:10]
        model_name = "Guide" + _safe_name(fingerprint)
        fields: dict[str, tuple[Any, Any]] = {}
        for name, child_schema in properties.items():
            annotation = _schema_type(child_schema, cache)
            default = ... if name in required else None
            fields[name] = (annotation, Field(default=default))
        model = create_model(
            model_name,
            __config__=ConfigDict(extra=extra, frozen=True),
            **fields,
        )
        cache[marker] = model
        return model
    return Any


def _build_models() -> tuple[type[BaseModel], type[BaseModel]]:
    schema = load_guide_schema()
    cache: dict[int, Any] = {}
    document_type = _schema_type(schema, cache)
    if not isinstance(document_type, type) or not issubclass(document_type, BaseModel):
        raise RuntimeError("Guide root schema did not produce a Pydantic model")

    draft_fields: dict[str, tuple[Any, Any]] = {}
    for name in COMPOSER_OWNED_FIELDS:
        field = document_type.model_fields[name]
        # Reuse the exact field annotation and requiredness from the frozen schema.
        draft_fields[name] = (
            field.annotation,
            Field(..., description=f"Composer-authored {name} section"),
        )
    draft_type = create_model(
        "GuideComposerDraft",
        __config__=ConfigDict(extra="forbid", frozen=True),
        **draft_fields,
    )
    document_type.__name__ = "GuideDocument"
    document_type.__qualname__ = "GuideDocument"
    return document_type, draft_type


GuideDocument, GuideComposerDraft = _build_models()


def guide_composer_json_schema() -> dict[str, Any]:
    """Return the composer-only structured-output schema, not the full guide."""
    return GuideComposerDraft.model_json_schema()


def assemble_guide_document(
    composer_payload: dict[str, Any],
    backend_fields: dict[str, Any],
) -> dict[str, Any]:
    """Validate composer content, inject backend-owned sections, validate full guide.

    Backend fields must be complete and exact. No composer-supplied backend keys
    are accepted; this prevents the LLM from inventing IDs, evidence, readiness,
    test results, counts, or publication metadata.
    """
    draft = GuideComposerDraft.model_validate(composer_payload)
    supplied_backend_keys = set(backend_fields)
    expected_backend_keys = set(BACKEND_OWNED_FIELDS)
    if supplied_backend_keys != expected_backend_keys:
        missing = sorted(expected_backend_keys - supplied_backend_keys)
        extra = sorted(supplied_backend_keys - expected_backend_keys)
        raise ValueError(f"backend guide fields mismatch; missing={missing}, extra={extra}")

    complete = {
        **draft.model_dump(mode="json", exclude_unset=True),
        **backend_fields,
    }
    validated = GuideDocument.model_validate(complete)
    return validated.model_dump(mode="json", exclude_unset=True)


def validate_guide_document(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate a complete guide and return JSON-safe data without dropping fields."""
    validated = GuideDocument.model_validate(payload)
    return validated.model_dump(mode="json", exclude_unset=True)
