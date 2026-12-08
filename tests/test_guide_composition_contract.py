from __future__ import annotations

import json
import unittest
from pathlib import Path
from datetime import datetime, timezone
from uuid import uuid4

from pydantic import ValidationError

from oauth_investigation_api.worker.guide_composition_contract import (
    GuideCompositionInput,
    GUIDE_ROOT_PROPERTIES,
    apply_frozen_guide_schema_rules,
)


class GuideCompositionInputContractTests(unittest.TestCase):
    def snapshot(self):
        app_id = uuid4()
        run_id = uuid4()
        investigation_id = uuid4()
        evidence_stage_id = uuid4()
        planning_stage_id = uuid4()
        browser_stage_id = uuid4()
        discovery_stage_id = uuid4()
        managed_stage_id = uuid4()
        resolution_stage_id = uuid4()
        source_id = uuid4()
        claim_id = uuid4()
        test_id = uuid4()
        excerpt = "Use the OAuth 2.0 authorization code flow."
        stages = [
            {"run_id": str(run_id), "stage_name": "application_resolution", "stage_run_id": str(resolution_stage_id), "attempt_number": 1, "status": "completed", "output_json": {"contract_version": "application_resolution.output.v1", "resolution_status": "resolved", "application_id": str(app_id), "canonical_application": {"canonical_name": "Example", "canonical_domain": "example.com", "website_url": None, "developer_url": None}}},
            {"run_id": str(run_id), "stage_name": "documentation_discovery", "stage_run_id": str(discovery_stage_id), "attempt_number": 1, "status": "completed", "output_json": {"contract_version": "documentation_discovery.output.v1", "discovery_status": "completed", "application": {"application_id": str(app_id), "canonical_name": "Example", "canonical_domain": "example.com"}, "sources": [{"source_id": str(source_id), "url": "https://developer.example.com/oauth", "canonical_url": None, "title": "OAuth docs", "authority": "official", "retrieval_status": "retrieved", "content_hash": "a" * 64}], "limitations": []}},
            {"run_id": str(run_id), "stage_name": "managed_oauth_lookup", "stage_run_id": str(managed_stage_id), "attempt_number": 1, "status": "completed", "output_json": {"contract_version": "managed_oauth_lookup.output.v1", "lookup_status": "unsupported", "application": {"application_id": str(app_id), "canonical_name": "Example", "canonical_domain": "example.com"}, "toolkit": None, "managed_auth": [], "provider_side_oauth_setup_required": None, "limitations": [], "sources": []}},
            {"run_id": str(run_id), "stage_name": "evidence_extraction", "stage_run_id": str(evidence_stage_id), "attempt_number": 1, "status": "completed", "output_json": {"contract_version": "evidence_extraction.output.v1", "extraction_status": "completed", "application": {"application_id": str(app_id), "canonical_name": "Example", "canonical_domain": "example.com"}, "claims": [{"claim_id": str(claim_id), "claim_key": "oauth_flow.authorization_code", "claim_text": excerpt, "claim_type": "redirect_uri", "evidence_status": "verified", "contradiction_group": None, "evidence_level": "official_documentation", "confidence": "high", "verification": "verified", "source_refs": [{"source_id": str(source_id), "source_url": "https://developer.example.com/oauth", "source_title": "OAuth docs", "content_hash": "a" * 64, "quote": excerpt, "location": "OAuth setup", "support_type": "direct"}]}]}},
            {"run_id": str(run_id), "stage_name": "test_planning", "stage_run_id": str(planning_stage_id), "attempt_number": 1, "status": "completed", "output_json": {"contract_version": "test_planning.output.v1", "planning_status": "completed", "application": {"application_id": str(app_id), "canonical_name": "Example", "canonical_domain": "example.com"}, "evidence_extraction": {"stage_run_id": str(evidence_stage_id), "contract_version": "evidence_extraction.output.v1"}, "tests": [{"test_run_id": str(test_id), "test_name": "Check docs", "test_type": "documentation_verification", "plan": {"execution_owner": "agent"}}]}},
            {"run_id": str(run_id), "stage_name": "browser_execution", "stage_run_id": str(browser_stage_id), "attempt_number": 1, "status": "completed", "output_json": {"contract_version": "browser_execution.output.v1", "execution_status": "completed", "application": {"application_id": str(app_id), "canonical_name": "Example", "canonical_domain": "example.com"}, "test_planning": {"stage_run_id": str(planning_stage_id), "contract_version": "test_planning.output.v1"}, "tests": [{"test_run_id": str(test_id), "test_name": "Check docs", "test_type": "documentation_verification", "status": "completed", "execution_result": {"outcome": "passed"}, "assertions": [], "artifacts": [], "browser_metadata": {}}]}},
        ]
        return {
            "investigation_id": str(investigation_id),
            "run_id": str(run_id),
            "application": {"application_id": str(app_id), "canonical_name": "Example", "canonical_domain": "example.com"},
            "scenario_input": {},
            "stages": stages,
            "sources": [{
                "id": str(source_id), "investigation_id": str(investigation_id), "run_id": str(run_id), "stage_run_id": str(discovery_stage_id), "stage_name": "documentation_discovery",
                "source_url": "https://developer.example.com/oauth", "canonical_url": None,
                "title": "OAuth docs", "source_authority": "official",
                "retrieval_status": "retrieved", "retrieved_at": datetime.now(timezone.utc).isoformat(),
                "content_hash": "a" * 64, "content_excerpt": excerpt, "metadata": {},
            }],
            "claims": [{
                "id": str(claim_id), "investigation_id": str(investigation_id), "run_id": str(run_id), "stage_run_id": str(evidence_stage_id), "claim_key": "oauth_flow.authorization_code",
                "claim_text": excerpt, "evidence_level": "official_documentation",
                "confidence": "high", "verification": "verified",
                "source_refs": [{
                    "source_id": str(source_id), "source_url": "https://developer.example.com/oauth",
                    "source_title": "OAuth docs", "content_hash": "a" * 64,
                    "quote": excerpt, "location": "OAuth setup", "support_type": "direct",
                }],
                "test_run_id": None, "observed_at": None,
                "metadata": {"claim_type": "redirect_uri", "evidence_status": "verified"},
            }],
            "tests": [{
                "id": str(test_id), "investigation_id": str(investigation_id), "run_id": str(run_id), "stage_run_id": str(planning_stage_id),
                "test_name": "Check docs", "test_type": "documentation_verification",
                "status": "completed", "test_plan": {"execution_owner": "agent"},
                "execution_result": {"outcome": "passed"}, "assertions": [],
                "artifacts": [], "browser_metadata": {}, "started_at": None, "completed_at": None,
            }],
        }

    def test_valid_snapshot_reconciles(self):
        result = GuideCompositionInput.model_validate(self.snapshot())
        self.assertEqual(len(result.claims), 1)
        self.assertEqual(len(result.tests), 1)

    def test_source_owned_by_another_stage_attempt_is_rejected(self):
        value = self.snapshot()
        value["sources"][0]["stage_run_id"] = str(uuid4())
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_claim_owned_by_another_evidence_attempt_is_rejected(self):
        value = self.snapshot()
        value["claims"][0]["stage_run_id"] = str(uuid4())
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_normalized_record_from_another_run_is_rejected(self):
        value = self.snapshot()
        value["tests"][0]["run_id"] = str(uuid4())
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_stage_from_another_run_is_rejected(self):
        value = self.snapshot()
        value["stages"][4]["run_id"] = str(uuid4())
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_failed_managed_oauth_stage_blocks_composition(self):
        value = self.snapshot()
        value["stages"][2]["status"] = "failed"
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_managed_oauth_failure_mapping_remains_unknown(self):
        from oauth_investigation_api.worker.guide_composition_contract import (
            UpstreamStage,
            map_managed_oauth,
        )
        stage = UpstreamStage(
            run_id=uuid4(),
            stage_name="managed_oauth_lookup",
            stage_run_id=uuid4(),
            attempt_number=1,
            status="failed",
            output_json={},
        )
        mapped = map_managed_oauth(stage)
        self.assertEqual(mapped["lookup_status"], "error")
        self.assertEqual(mapped["availability"], "unknown")

    def test_no_identity_matched_toolkit_is_not_mistaken_for_provider_oauth_support(self):
        from oauth_investigation_api.worker.guide_composition_contract import (
            UpstreamStage,
            map_managed_oauth,
        )
        stage = UpstreamStage(
            run_id=uuid4(),
            stage_name="managed_oauth_lookup",
            stage_run_id=uuid4(),
            attempt_number=1,
            status="completed",
            output_json={
                "contract_version": "managed_oauth_lookup.output.v1",
                "lookup_status": "unsupported",
                "toolkit": None,
                "provider_side_oauth_setup_required": None,
                "limitations": [],
            },
        )
        mapped = map_managed_oauth(stage)
        self.assertEqual(mapped["lookup_status"], "not_found")
        self.assertEqual(mapped["availability"], "unavailable")
        self.assertEqual(mapped["custom_oauth_app_required"], "unknown")
        self.assertTrue(mapped["limitations"])

    def test_upstream_needs_review_stage_cannot_be_composed(self):
        data = self.snapshot()
        browser = next(item for item in data["stages"] if item["stage_name"] == "browser_execution")
        browser["status"] = "needs_review"
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(data)

    def test_running_test_cannot_be_composed(self):
        data = self.snapshot()
        data["tests"][0]["status"] = "running"
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(data)

    def test_application_resolution_identity_must_match_application_record(self):
        data = self.snapshot()
        resolution = next(item for item in data["stages"] if item["stage_name"] == "application_resolution")
        resolution["output_json"]["canonical_application"]["canonical_domain"] = "other.example"
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(data)

    def test_documentation_source_output_must_match_persisted_source(self):
        data = self.snapshot()
        discovery = next(item for item in data["stages"] if item["stage_name"] == "documentation_discovery")
        discovery["output_json"]["sources"][0]["content_hash"] = "c" * 64
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(data)

    def test_missing_upstream_stage_rejected(self):
        value = self.snapshot()
        value["stages"] = value["stages"][:-1]
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_claim_cannot_reference_unknown_source(self):
        value = self.snapshot()
        value["claims"][0]["source_refs"][0]["source_id"] = str(uuid4())
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_claim_metadata_must_match_stage_output(self):
        value = self.snapshot()
        value["stages"][3]["output_json"]["claims"][0]["claim_type"] = "client_secret"
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_claim_contradiction_group_must_match_normalized_row(self):
        value = self.snapshot()
        value["stages"][3]["output_json"]["claims"][0]["contradiction_group"] = "conflict-1"
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_claim_source_url_must_match_normalized_source(self):
        value = self.snapshot()
        value["claims"][0]["source_refs"][0]["source_url"] = "https://evil.example/"
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_claim_quote_must_exist_in_persisted_excerpt(self):
        value = self.snapshot()
        value["claims"][0]["source_refs"][0]["quote"] = "Not in the excerpt"
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_claim_cannot_cite_non_official_or_unretrieved_source(self):
        value = self.snapshot()
        value["sources"][0]["source_authority"] = "community"
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_test_stage_run_id_is_required(self):
        value = self.snapshot()
        value["tests"][0]["stage_run_id"] = None
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_browser_execution_must_include_every_terminal_test(self):
        value = self.snapshot()
        value["stages"][5]["output_json"]["tests"] = []
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_browser_execution_payload_must_match_normalized_test_row(self):
        value = self.snapshot()
        value["stages"][5]["output_json"]["tests"][0]["execution_result"] = {"outcome": "tampered"}
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_browser_execution_assertions_must_match_normalized_test_row(self):
        value = self.snapshot()
        value["stages"][5]["output_json"]["tests"][0]["assertions"] = [{"status": "passed"}]
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_claim_test_run_reference_must_exist(self):
        value = self.snapshot()
        value["claims"][0]["test_run_id"] = str(uuid4())
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_browser_execution_must_reference_selected_planning_stage(self):
        value = self.snapshot()
        value["stages"][5]["output_json"]["test_planning"]["stage_run_id"] = str(uuid4())
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_stage_application_identity_must_match(self):
        value = self.snapshot()
        value["stages"][3]["output_json"]["application"]["canonical_domain"] = "other.example"
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)

    def test_unknown_fields_are_rejected_in_input_contract(self):
        value = self.snapshot()
        value["unexpected"] = True
        with self.assertRaises(ValidationError):
            GuideCompositionInput.model_validate(value)


class ManagedOAuthMappingTests(unittest.TestCase):
    def stage(self, lookup_status, *, status="completed", schemes=None, matched=None, provider_setup=None):
        from oauth_investigation_api.worker.guide_composition_contract import UpstreamStage
        has_toolkit = (lookup_status == "supported") if matched is None else matched
        if provider_setup is None and lookup_status == "supported":
            provider_setup = False
        return UpstreamStage.model_validate({
            "run_id": str(uuid4()),
            "stage_name": "managed_oauth_lookup",
            "stage_run_id": str(uuid4()),
            "attempt_number": 1,
            "status": status,
            "output_json": {
                "contract_version": "managed_oauth_lookup.output.v1",
                "lookup_status": lookup_status,
                "toolkit": ({
                    "slug": "example",
                    "name": "Example",
                    "managed_auth_schemes": schemes or ["oauth2"],
                } if has_toolkit else None),
                "provider_side_oauth_setup_required": provider_setup,
                "limitations": [],
            },
        })

    def test_supported_oauth2_maps_to_found_and_available(self):
        from oauth_investigation_api.worker.guide_composition_contract import map_managed_oauth
        result = map_managed_oauth(self.stage("supported"))
        self.assertEqual(result["lookup_status"], "found")
        self.assertEqual(result["availability"], "available")
        self.assertEqual(result["auth_scheme"], "oauth2")
        self.assertEqual(result["custom_oauth_app_required"], "not_required")
        self.assertEqual(result["scenario_compatibility"], "unknown")

    def test_no_identity_match_maps_to_not_found(self):
        from oauth_investigation_api.worker.guide_composition_contract import map_managed_oauth
        result = map_managed_oauth(self.stage("unsupported"))
        self.assertEqual(result["lookup_status"], "not_found")
        self.assertEqual(result["availability"], "unavailable")
        self.assertEqual(result["custom_oauth_app_required"], "unknown")

    def test_matched_toolkit_without_oauth2_is_found_but_unavailable(self):
        from oauth_investigation_api.worker.guide_composition_contract import map_managed_oauth
        result = map_managed_oauth(
            self.stage("unsupported", matched=True, schemes=["api_key"], provider_setup=True)
        )
        self.assertEqual(result["lookup_status"], "found")
        self.assertEqual(result["availability"], "unavailable")
        self.assertEqual(result["custom_oauth_app_required"], "required")

    def test_ambiguous_match_maps_to_partial_and_unknown(self):
        from oauth_investigation_api.worker.guide_composition_contract import map_managed_oauth
        result = map_managed_oauth(self.stage("ambiguous"))
        self.assertEqual(result["lookup_status"], "partial")
        self.assertEqual(result["availability"], "unknown")
        self.assertEqual(result["custom_oauth_app_required"], "unknown")

    def test_failed_stage_maps_to_error_even_if_output_claims_supported(self):
        from oauth_investigation_api.worker.guide_composition_contract import map_managed_oauth
        result = map_managed_oauth(self.stage("supported", status="failed"))
        self.assertEqual(result["lookup_status"], "error")
        self.assertEqual(result["availability"], "unknown")
        self.assertEqual(result["custom_oauth_app_required"], "unknown")
        self.assertIsNone(result["auth_scheme"])

    def test_wrong_stage_rejected(self):
        from oauth_investigation_api.worker.guide_composition_contract import map_managed_oauth, UpstreamStage
        stage = UpstreamStage.model_validate({
            "run_id": str(uuid4()), "stage_name": "test_planning", "stage_run_id": str(uuid4()),
            "attempt_number": 1, "status": "completed", "output_json": {},
        })
        with self.assertRaises(ValueError):
            map_managed_oauth(stage)

    def test_unknown_contract_version_fails_closed(self):
        from oauth_investigation_api.worker.guide_composition_contract import map_managed_oauth, UpstreamStage
        stage = UpstreamStage.model_validate({
            "run_id": str(uuid4()), "stage_name": "managed_oauth_lookup", "stage_run_id": str(uuid4()),
            "attempt_number": 1, "status": "completed",
            "output_json": {"contract_version": "unexpected"},
        })
        result = map_managed_oauth(stage)
        self.assertEqual(result["lookup_status"], "error")
        self.assertEqual(result["availability"], "unknown")


class FrozenGuideSchemaRulesTests(unittest.TestCase):
    def test_root_is_closed_but_applicability_remains_open(self):
        schema = {
            "type": "object",
            "properties": {
                key: {} for key in GUIDE_ROOT_PROPERTIES
            },
            "required": list(GUIDE_ROOT_PROPERTIES),
        }
        schema["properties"]["evidence_summary"] = {
            "type": "array",
            "items": {"type": "object", "properties": {"applicability": {"type": "object"}}},
        }
        result = apply_frozen_guide_schema_rules(schema)
        self.assertIs(result["additionalProperties"], False)
        self.assertEqual(
            result["properties"]["evidence_summary"]["items"]["properties"]["applicability"],
            {"type": "object"},
        )
        self.assertNotIn("additionalProperties", result["properties"]["evidence_summary"]["items"])


    def test_committed_frozen_schema_artifact_is_root_strict_only(self):
        schema_path = Path(__file__).parents[1] / "docs" / "schemas" / "oauth-guide-1.0.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        result = apply_frozen_guide_schema_rules(schema)
        self.assertEqual(len(result["properties"]), 18)
        self.assertIs(result["additionalProperties"], False)
        self.assertEqual(
            result["properties"]["evidence_summary"]["items"]["properties"]["applicability"],
            {"type": "object"},
        )

    def test_missing_or_extra_root_property_rejected(self):
        schema = {
            "type": "object",
            "properties": {key: {} for key in GUIDE_ROOT_PROPERTIES},
            "required": list(GUIDE_ROOT_PROPERTIES),
        }
        schema["properties"]["extra"] = {}
        with self.assertRaises(ValueError):
            apply_frozen_guide_schema_rules(schema)

    def test_closed_applicability_object_is_rejected(self):
        schema = {
            "type": "object",
            "properties": {key: {} for key in GUIDE_ROOT_PROPERTIES},
            "required": list(GUIDE_ROOT_PROPERTIES),
        }
        schema["properties"]["evidence_summary"] = {
            "items": {"properties": {"applicability": {"type": "object", "additionalProperties": False}}}
        }
        with self.assertRaises(ValueError):
            apply_frozen_guide_schema_rules(schema)


if __name__ == "__main__":
    unittest.main()

