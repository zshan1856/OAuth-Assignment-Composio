from __future__ import annotations

import unittest
from uuid import uuid4

from oauth_investigation_api.worker.guide_composition import compose_guide
from oauth_investigation_api.worker.guide_validation_stage import (
    GuideValidationError,
    validate_guide_semantics,
)
from test_guide_composition import draft, snapshot


class GuideValidationContractTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.snapshot = snapshot()

        async def composer(_context, _schema):
            return draft()

        self.stage7 = await compose_guide(self.snapshot, composer)

    async def test_valid_guide_passes_schema_and_provenance_validation(self):
        result = validate_guide_semantics(
            self.stage7["guide_json"],
            expected_run_id=self.snapshot.run_id,
            snapshot=self.snapshot,
        )
        self.assertEqual(result["validation_status"], "valid")
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["summary"]["finding_count"], 0)
        self.assertEqual(len(result["guide_sha256"]), 64)

    def test_wrong_run_identity_is_rejected(self):
        guide = dict(self.stage7["guide_json"])
        guide["metadata"] = dict(guide["metadata"], investigation_run_id="00000000-0000-0000-0000-000000000000")
        with self.assertRaises(GuideValidationError) as raised:
            validate_guide_semantics(
                guide, expected_run_id=self.snapshot.run_id, snapshot=self.snapshot
            )
        self.assertEqual(str(raised.exception), "guide_run_identity_mismatch")

    def test_tampered_source_metadata_is_rejected(self):
        guide = dict(self.stage7["guide_json"])
        guide["sources"] = [dict(guide["sources"][0], title="Fabricated source title")]
        with self.assertRaises(GuideValidationError) as raised:
            validate_guide_semantics(
                guide, expected_run_id=self.snapshot.run_id, snapshot=self.snapshot
            )
        self.assertEqual(str(raised.exception), "guide_sources_provenance_mismatch")

    def test_unknown_claim_reference_is_rejected(self):
        guide = dict(self.stage7["guide_json"])
        guide["setup_steps"] = [{
            "step_number": 1, "step_key": "configure", "title": "Configure",
            "description": "Configure OAuth.", "action_type": "oauth_configuration",
            "responsible_party": "human", "required": True, "estimated_minutes": None,
            "portal_url": None, "instructions": [], "expected_outcome": "Configured",
            "depends_on": [], "evidence_claim_keys": ["missing.claim"], "warnings": [],
        }]
        with self.assertRaises(GuideValidationError) as raised:
            validate_guide_semantics(
                guide, expected_run_id=self.snapshot.run_id, snapshot=self.snapshot
            )
        self.assertEqual(str(raised.exception), "guide_claim_reference_missing")

    def test_planned_test_cannot_be_reported_as_passed(self):
        guide = dict(self.stage7["guide_json"])
        guide["testing"] = {
            **guide["testing"],
            "checks_performed": [{
                "test_key": str(self.snapshot.tests[0].id),
                "title": "Planned check", "description": "Not executed",
                "test_type": "documentation_verification", "status": "passed",
                "executed_at": None, "observed_result": "Passed",
                "test_run_id": str(self.snapshot.tests[0].id),
                "evidence_claim_keys": ["redirect_uri.exact"], "limitations": [],
            }],
            "checks_not_performed": [],
            "summary": {"total": 1, "passed": 1, "failed": 0, "blocked": 0,
                        "skipped": 0, "inconclusive": 0},
        }
        with self.assertRaises(GuideValidationError) as raised:
            validate_guide_semantics(
                guide, expected_run_id=self.snapshot.run_id, snapshot=self.snapshot
            )
        self.assertEqual(str(raised.exception), "planned_test_reported_as_executed")

    async def test_conflicting_claim_is_recorded_without_blocking_publication(self):
        conflicted_claim = self.snapshot.claims[0].model_copy(
            update={
                "verification": "conflicting",
                "metadata": {**self.snapshot.claims[0].metadata, "evidence_status": "conflicting"},
            }
        )
        conflicted_stages = []
        for stage in self.snapshot.stages:
            if stage.stage_name == "evidence_extraction":
                evidence_output = dict(stage.output_json)
                evidence_claims = [dict(item) for item in evidence_output["claims"]]
                evidence_claims[0]["verification"] = "conflicting"
                evidence_claims[0]["evidence_status"] = "conflicting"
                evidence_output["claims"] = evidence_claims
                conflicted_stages.append(stage.model_copy(update={"output_json": evidence_output}))
            else:
                conflicted_stages.append(stage)
        conflicted_snapshot = self.snapshot.model_copy(
            update={"claims": [conflicted_claim], "stages": conflicted_stages}
        )

        async def composer(_context, _schema):
            return draft()

        conflicted_stage7 = await compose_guide(conflicted_snapshot, composer)
        result = validate_guide_semantics(
            conflicted_stage7["guide_json"],
            expected_run_id=conflicted_snapshot.run_id,
            snapshot=conflicted_snapshot,
        )
        self.assertEqual(result["validation_status"], "valid")
        self.assertEqual(result["findings"][0]["code"], "conflicting_evidence_claim")

    async def test_source_without_validated_claim_support_is_recorded_without_blocking(self):
        extra = self.snapshot.sources[0].model_copy(update={
            "id": uuid4(),
            "source_url": "https://example.com/approval",
            "canonical_url": "https://example.com/approval",
            "title": "Approval guidance",
            "content_hash": "b" * 64,
            "content_excerpt": "Approval guidance is available for review.",
            "metadata": {"document_category": "approval_and_verification"},
        })
        updated_stages = []
        for stage in self.snapshot.stages:
            if stage.stage_name == "documentation_discovery":
                output = dict(stage.output_json)
                output["sources"] = [
                    *output["sources"],
                    {
                        "source_id": str(extra.id),
                        "url": extra.source_url,
                        "canonical_url": extra.canonical_url,
                        "title": extra.title,
                        "authority": "official",
                        "retrieval_status": "retrieved",
                        "content_hash": extra.content_hash,
                    },
                ]
                updated_stages.append(stage.model_copy(update={"output_json": output}))
            else:
                updated_stages.append(stage)
        expanded_snapshot = self.snapshot.model_copy(update={
            "sources": [*self.snapshot.sources, extra],
            "stages": updated_stages,
        })

        async def composer(_context, _schema):
            return draft()

        stage7 = await compose_guide(expanded_snapshot, composer)
        result = validate_guide_semantics(
            stage7["guide_json"],
            expected_run_id=expanded_snapshot.run_id,
            snapshot=expanded_snapshot,
        )
        self.assertEqual(result["validation_status"], "valid")
        self.assertTrue(any(
            finding["code"] == "source_without_validated_claim_support"
            for finding in result["findings"]
        ))

    async def test_managed_auth_lookup_source_is_not_treated_as_provider_documentation(self):
        managed_stage = next(
            item for item in self.snapshot.stages
            if item.stage_name == "managed_oauth_lookup"
        )
        managed_source = self.snapshot.sources[0].model_copy(update={
            "id": uuid4(),
            "stage_run_id": managed_stage.stage_run_id,
            "stage_name": "managed_oauth_lookup",
            "source_url": "https://managed-auth.example/directory/example-app",
            "canonical_url": "https://managed-auth.example/directory/example-app",
            "title": "Composio managed-auth directory record",
            "content_hash": "c" * 64,
            "content_excerpt": "Managed OAuth directory metadata.",
            "metadata": {"document_category": "managed_auth_directory"},
        })
        updated_stages = []
        for stage in self.snapshot.stages:
            if stage.stage_name == "managed_oauth_lookup":
                output = dict(stage.output_json)
                output["sources"] = [{
                    "source_id": str(managed_source.id),
                    "url": managed_source.source_url,
                    "title": managed_source.title,
                    "authority": managed_source.source_authority,
                    "retrieval_status": managed_source.retrieval_status,
                    "content_hash": managed_source.content_hash,
                }]
                updated_stages.append(stage.model_copy(update={"output_json": output}))
            else:
                updated_stages.append(stage)
        expanded_snapshot = self.snapshot.model_copy(update={
            "sources": [*self.snapshot.sources, managed_source],
            "stages": updated_stages,
        })

        async def composer(_context, _schema):
            return draft()

        stage7 = await compose_guide(expanded_snapshot, composer)
        result = validate_guide_semantics(
            stage7["guide_json"],
            expected_run_id=expanded_snapshot.run_id,
            snapshot=expanded_snapshot,
        )
        self.assertEqual(result["validation_status"], "valid")
        self.assertFalse(any(
            finding["code"] == "source_without_validated_claim_support"
            and finding["path"] == "sources/" + str(managed_source.id)
            for finding in result["findings"]
        ))

    def test_credential_sensitivity_mismatch_still_blocks_publication(self):
        guide = dict(self.stage7["guide_json"])
        oauth = dict(guide["oauth_configuration"])
        oauth["credentials_required"] = [{
            "credential_type": "client_secret",
            "display_name": "Client secret",
            "purpose": "Authenticates the OAuth client.",
            "required": False,
            "sensitive": False,
            "where_to_obtain": None,
            "evidence_claim_keys": [],
        }]
        guide["oauth_configuration"] = oauth
        result = validate_guide_semantics(
            guide, expected_run_id=self.snapshot.run_id, snapshot=self.snapshot
        )
        self.assertEqual(result["validation_status"], "needs_review")
        self.assertTrue(any(
            finding["code"] == "credential_sensitivity_mismatch"
            for finding in result["findings"]
        ))

    def test_unsupported_redirect_rule_is_recorded_without_blocking(self):
        guide = dict(self.stage7["guide_json"])
        oauth = dict(guide["oauth_configuration"])
        oauth["redirect_uri_requirements"] = [{
            "environment": "all",
            "requirement": "Redirect URI must match exactly.",
            "https_required": True,
            "exact_match_required": True,
            "localhost_allowed": False,
            "trailing_slash_sensitive": False,
            "additional_rules": [],
            "evidence_claim_keys": [],
        }]
        guide["oauth_configuration"] = oauth
        result = validate_guide_semantics(
            guide, expected_run_id=self.snapshot.run_id, snapshot=self.snapshot
        )
        self.assertEqual(result["validation_status"], "valid")
        self.assertTrue(any(
            finding["code"] == "unsupported_redirect_uri_rule"
            for finding in result["findings"]
        ))

    def test_setup_dependency_cycle_is_rejected(self):
        guide = dict(self.stage7["guide_json"])
        base = {
            "title": "Step", "description": "Do work", "action_type": "other",
            "responsible_party": "human", "required": True, "estimated_minutes": None,
            "portal_url": None, "instructions": [], "expected_outcome": "Done",
            "evidence_claim_keys": [], "warnings": [],
        }
        guide["setup_steps"] = [
            {**base, "step_number": 1, "step_key": "one", "depends_on": ["two"]},
            {**base, "step_number": 2, "step_key": "two", "depends_on": ["one"]},
        ]
        with self.assertRaises(GuideValidationError) as raised:
            validate_guide_semantics(
                guide, expected_run_id=self.snapshot.run_id, snapshot=self.snapshot
            )
        self.assertEqual(str(raised.exception), "setup_step_dependency_cycle")


if __name__ == "__main__":
    unittest.main()
