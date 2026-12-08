from __future__ import annotations

import json
import unittest
from pathlib import Path

from pydantic import ValidationError

from oauth_investigation_api.worker.guide_composition_models import (
    BACKEND_OWNED_FIELDS,
    COMPOSER_OWNED_FIELDS,
    GuideComposerDraft,
    GuideDocument,
    assemble_guide_document,
    guide_composer_json_schema,
    validate_guide_document,
)


ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "docs" / "schemas" / "oauth-guide-1.0.schema.json"
PACKAGE_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "oauth_investigation_api"
    / "schemas"
    / "oauth-guide-1.0.schema.json"
)


def example_from_schema(schema):
    """Build a minimal valid JSON instance from the committed JSON Schema."""
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    if "anyOf" in schema:
        non_null = [item for item in schema["anyOf"] if item.get("type") != "null"]
        return example_from_schema(non_null[0]) if non_null else None
    kind = schema.get("type")
    if kind == "object":
        properties = schema.get("properties")
        if properties is None:
            return {}
        required = schema.get("required", [])
        return {key: example_from_schema(properties[key]) for key in required}
    if kind == "array":
        return []
    if kind == "string":
        if schema.get("format") == "uuid":
            return "00000000-0000-4000-8000-000000000001"
        if schema.get("format") == "date-time":
            return "2026-12-07T12:00:00Z"
        if schema.get("format") == "uri":
            return "https://example.com/docs"
        return "example"
    if kind == "integer":
        return schema.get("minimum", 1)
    if kind == "number":
        return schema.get("minimum", 0)
    if kind == "boolean":
        return False
    if kind == "null":
        return None
    return None


class GuideCompositionModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        cls.valid_document = example_from_schema(cls.schema)

    def test_packaged_schema_matches_the_documented_frozen_schema(self):
        self.assertEqual(
            PACKAGE_SCHEMA_PATH.read_bytes(),
            SCHEMA_PATH.read_bytes(),
        )

    def test_model_has_exact_frozen_root_contract(self):
        self.assertEqual(set(GuideDocument.model_fields), set(self.schema["properties"]))
        self.assertEqual(set(GuideDocument.model_fields), set(self.schema["required"]))
        self.assertEqual(set(GuideDocument.model_fields), set(COMPOSER_OWNED_FIELDS) | set(BACKEND_OWNED_FIELDS))

    def test_complete_minimal_guide_validates_and_round_trips(self):
        result = validate_guide_document(self.valid_document)
        self.assertEqual(set(result), set(self.schema["properties"]))
        self.assertEqual(result["schema_version"], "1.0")
        optional_application_fields = (
            set(self.schema["properties"]["application"]["properties"])
            - set(self.schema["properties"]["application"].get("required", []))
        )
        omitted = optional_application_fields - set(self.valid_document["application"])
        self.assertTrue(omitted.isdisjoint(result["application"]))

    def test_unknown_root_property_is_rejected(self):
        payload = dict(self.valid_document)
        payload["invented_root_field"] = True
        with self.assertRaises(ValidationError):
            GuideDocument.model_validate(payload)

    def test_missing_required_root_property_is_rejected(self):
        payload = dict(self.valid_document)
        payload.pop("application")
        with self.assertRaises(ValidationError):
            GuideDocument.model_validate(payload)

    def test_applicability_remains_an_open_object(self):
        payload = dict(self.valid_document)
        payload["evidence_summary"] = [{
            "claim_key": "oauth.redirect_uri",
            "claim_text": "Redirect URI must match the registered value",
            "claim_value": "https://example.com/callback",
            "claim_category": "redirect_uri",
            "evidence_level": "official_documentation",
            "confidence_level": "high",
            "verification_status": "verified",
            "source_keys": [],
            "test_run_ids": [],
            "applicability": {
                "type": "conditional",
                "scenario_id": "sample-scenario",
                "future_extension": {"flag": True},
            },
            "limitations": [],
            "conflicts_with_claim_keys": [],
        }]
        validated = GuideDocument.model_validate(payload)
        self.assertEqual(
            validated.model_dump(mode="json")["evidence_summary"][0]["applicability"]["future_extension"],
            {"flag": True},
        )

    def test_nested_objects_keep_json_schema_default_open_behavior(self):
        payload = dict(self.valid_document)
        payload["application"] = {**payload["application"], "future_provider_field": "preserved"}
        result = GuideDocument.model_validate(payload).model_dump(mode="json")
        self.assertEqual(result["application"]["future_provider_field"], "preserved")

    def test_composer_schema_contains_only_composer_owned_root_fields(self):
        output_schema = guide_composer_json_schema()
        self.assertEqual(set(output_schema["properties"]), set(COMPOSER_OWNED_FIELDS))
        self.assertEqual(set(output_schema["required"]), set(COMPOSER_OWNED_FIELDS))
        self.assertFalse(set(output_schema["properties"]) & set(BACKEND_OWNED_FIELDS))
        self.assertIs(output_schema["additionalProperties"], False)

    def test_composer_cannot_supply_backend_owned_fields(self):
        payload = {key: self.valid_document[key] for key in COMPOSER_OWNED_FIELDS}
        payload["metadata"] = self.valid_document["metadata"]
        with self.assertRaises(ValidationError):
            GuideComposerDraft.model_validate(payload)

    def test_backend_assembly_requires_exact_backend_field_set(self):
        composer = {key: self.valid_document[key] for key in COMPOSER_OWNED_FIELDS}
        backend = {key: self.valid_document[key] for key in BACKEND_OWNED_FIELDS}
        assembled = assemble_guide_document(composer, backend)
        self.assertEqual(set(assembled), set(self.schema["properties"]))
        with self.assertRaises(ValueError):
            assemble_guide_document(composer, {key: value for key, value in backend.items() if key != "metadata"})

    def test_assembled_guide_rejects_wrong_backend_owned_data(self):
        composer = {key: self.valid_document[key] for key in COMPOSER_OWNED_FIELDS}
        backend = {key: self.valid_document[key] for key in BACKEND_OWNED_FIELDS}
        backend["metadata"] = {"guide_version": "not-an-integer"}
        with self.assertRaises(ValidationError):
            assemble_guide_document(composer, backend)


if __name__ == "__main__":
    unittest.main()
