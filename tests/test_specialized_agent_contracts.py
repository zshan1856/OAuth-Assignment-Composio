from __future__ import annotations

import unittest

from pydantic import ValidationError

from oauth_investigation_api.worker.openai_structured_composer import OpenAIStructuredGenerationError
from oauth_investigation_api.worker.specialized_agent_contracts import (
    build_agent_failure_assessment,
    validate_agent_envelope,
    validate_application_resolution_proposal,
    validate_documentation_assessment,
    validate_test_planning_proposal,
)


class SpecializedAgentContractTests(unittest.TestCase):

    def test_agent_failure_assessment_preserves_failure_classes(self):
        cases = [
            ("specialized_agent_transport_error", "unavailable"),
            ("specialized_agent_rate_limited", "rate_limited"),
            ("specialized_agent_output_incomplete", "incomplete"),
            ("specialized_agent_output_invalid", "invalid"),
            ("agent_proposal_invalid", "invalid"),
        ]
        for code, expected in cases:
            with self.subTest(code=code):
                assessment = build_agent_failure_assessment(
                    "test_planner", OpenAIStructuredGenerationError(code)
                )
                self.assertEqual(assessment["status"], expected)
                self.assertEqual(assessment["failure_code"], code)
                self.assertTrue(assessment["limitations"])

    def test_agent_envelope_rejects_wrong_version_and_agent(self):
        raw = {
            "contract_version": "agent.output.v2",
            "agent_name": "evidence_extractor",
            "status": "completed",
            "result": {},
            "limitations": [],
            "review_questions": [],
        }
        with self.assertRaisesRegex(ValueError, "agent_contract_version_mismatch"):
            validate_agent_envelope(
                raw, contract_version="agent.output.v1", agent_name="evidence_extractor"
            )
        raw["contract_version"] = "agent.output.v1"
        with self.assertRaisesRegex(ValueError, "agent_identity_mismatch"):
            validate_agent_envelope(
                raw, contract_version="agent.output.v1", agent_name="test_planner"
            )

    def test_refusal_cannot_smuggle_a_result(self):
        raw = {
            "contract_version": "agent.output.v1",
            "agent_name": "test_planner",
            "status": "refused",
            "result": {"proposals": [{"objective": "do something"}]},
            "limitations": ["refused"],
            "review_questions": [],
        }
        with self.assertRaisesRegex(ValueError, "refusal_must_not_include_result"):
            validate_agent_envelope(
                raw, contract_version="agent.output.v1", agent_name="test_planner"
            )

    def test_application_resolver_can_only_select_known_candidate(self):
        proposal = {
            "selected_candidate_id": "app-1",
            "candidate_rationales": [
                {"candidate_id": "app-1", "reason": "name and domain align"}
            ],
            "ambiguity": "low",
            "scenario_interpretation": "team workspace",
        }
        result = validate_application_resolution_proposal(
            proposal, candidate_ids={"app-1"}
        )
        self.assertEqual(result.selected_candidate_id, "app-1")
        proposal["selected_candidate_id"] = "app-2"
        with self.assertRaisesRegex(ValueError, "unknown_application_candidate"):
            validate_application_resolution_proposal(
                proposal, candidate_ids={"app-1"}
            )

    def test_documentation_assessment_cannot_invent_sources_or_gaps(self):
        raw = {
            "source_assessments": [
                {"source_id": "source-1", "relevance": "high", "reason": "OAuth setup"}
            ],
            "coverage_gaps": ["approval"],
            "research_questions": ["Is production approval required?"],
        }
        result = validate_documentation_assessment(
            raw, source_ids={"source-1"}, allowed_gaps={"approval"}
        )
        self.assertEqual(result.coverage_gaps, ["approval"])
        raw["source_assessments"][0]["source_id"] = "source-not-fetched"
        with self.assertRaisesRegex(ValueError, "unknown_documentation_source"):
            validate_documentation_assessment(
                raw, source_ids={"source-1"}, allowed_gaps={"approval"}
            )

    def test_test_planner_cannot_reference_unknown_claim_or_propose_unsafe_mode(self):
        raw = {
            "proposals": [{
                "objective": "Verify callback URI documentation",
                "rationale": "A verified claim exists",
                "source_claim_ids": ["claim-1"],
                "suggested_execution_mode": "read_only_browser",
                "expected_observation": "The documented callback URI is visible",
            }],
            "omitted_checks": [],
        }
        self.assertEqual(
            len(validate_test_planning_proposal(raw, claim_ids={"claim-1"}).proposals), 1
        )
        # A proposal citing an unknown claim is dropped, not trusted.
        raw["proposals"][0]["source_claim_ids"] = ["claim-unknown"]
        self.assertEqual(
            validate_test_planning_proposal(raw, claim_ids={"claim-1"}).proposals, []
        )
        # A claim key is mapped to its claim ID.
        raw["proposals"][0]["source_claim_ids"] = ["redirect.exact"]
        mapped = validate_test_planning_proposal(
            raw, claim_ids={"claim-1"}, claim_key_to_id={"redirect.exact": "claim-1"}
        )
        self.assertEqual(mapped.proposals[0].source_claim_ids, ["claim-1"])
        # An unsafe execution mode is never accepted.
        raw["proposals"][0]["source_claim_ids"] = ["claim-1"]
        raw["proposals"][0]["suggested_execution_mode"] = "submit_provider_app"
        self.assertEqual(
            validate_test_planning_proposal(raw, claim_ids={"claim-1"}).proposals, []
        )
        # Over-long text is trimmed rather than failing the whole response.
        raw["proposals"][0]["suggested_execution_mode"] = "human_review"
        raw["proposals"][0]["objective"] = "x" * 900
        trimmed = validate_test_planning_proposal(raw, claim_ids={"claim-1"})
        self.assertEqual(len(trimmed.proposals[0].objective), 500)


if __name__ == "__main__":
    unittest.main()
