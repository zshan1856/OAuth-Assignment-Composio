from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timezone
from uuid import uuid4

from oauth_investigation_api.worker.test_planning import (
    COVERAGE_CATEGORIES,
    OUTPUT_CONTRACT,
    _safety_boundaries,
    build_test_plan,
    TestPlanningStage,
)
from oauth_investigation_api.worker.lease import WorkerLease


def claim(
    *,
    claim_type="oauth_flow",
    status="verified",
    key="oauth_flow.authorization_code",
    text="Use the OAuth 2.0 authorization code flow.",
):
    source_id = str(uuid4())
    return {
        "claim_id": str(uuid4()),
        "claim_key": key,
        "claim_text": text,
        "claim_type": claim_type,
        "evidence_status": status,
        "evidence_level": "official_documentation" if status in {"verified", "conflicting"} else (
            "inferred" if status == "inferred" else "unknown"
        ),
        "confidence": "high",
        "verification": "verified" if status == "verified" else (
            "conflicting" if status == "conflicting" else "not_verified"
        ),
        "source_refs": [{
            "source_id": source_id,
            "source_url": "https://developer.example.com/oauth",
            "source_title": "OAuth documentation",
            "content_hash": "a" * 64,
            "quote": text,
            "location": "OAuth setup",
            "support_type": "direct" if status == "verified" else (
                "contradiction" if status == "conflicting" else "inference"
            ),
        }],
    }


class TestPlanningPolicyTests(unittest.TestCase):
    def test_verified_claim_creates_agent_read_only_documentation_check(self):
        plans, coverage, limitations = build_test_plan(
            [claim()], application_name="Example App"
        )
        documentation = [p for p in plans if p["test_type"] == "documentation_verification"]
        self.assertEqual(len(documentation), 1)
        item = documentation[0]["plan"]
        self.assertEqual(item["execution_owner"], "agent")
        self.assertEqual(item["execution_mode"], "read_only_browser")
        self.assertEqual(item["safety_classification"], "read_only")
        self.assertFalse(item["requires_credentials"])
        self.assertFalse(item["requires_user_approval"])
        self.assertEqual(coverage["oauth_flow"]["evidence_status"], "found")
        self.assertEqual(limitations, [])

    def test_configuration_claim_requires_human_and_credentials(self):
        plans, _, _ = build_test_plan(
            [claim(
                claim_type="redirect_uri",
                key="redirect_uri.callback",
                text="Register the callback URL https://app.example.com/callback.",
            )],
            application_name="Example App",
        )
        human = [p for p in plans if p["test_type"] == "provider_configuration_review"]
        self.assertEqual(len(human), 1)
        plan = human[0]["plan"]
        self.assertEqual(plan["execution_owner"], "human")
        self.assertEqual(plan["execution_mode"], "human_read_only_review")
        self.assertEqual(plan["safety_classification"], "human_only")
        self.assertTrue(plan["requires_credentials"])
        self.assertTrue(plan["requires_user_approval"])

    def test_uncertain_claim_is_not_promoted_and_gets_reconciliation(self):
        plans, coverage, _ = build_test_plan(
            [claim(status="inferred")], application_name="Example App"
        )
        self.assertEqual(coverage["oauth_flow"]["evidence_status"], "inferred")
        self.assertTrue(any(p["test_type"] == "evidence_reconciliation" for p in plans))
        self.assertTrue(any(p["test_type"] == "human_evidence_review" for p in plans))
        self.assertFalse(any(
            p["plan"]["execution_mode"] == "provider_write" for p in plans
        ))

    def test_missing_categories_are_not_treated_as_negative_facts(self):
        plans, coverage, _ = build_test_plan([], application_name="Example App")
        self.assertEqual(set(coverage), set(COVERAGE_CATEGORIES))
        self.assertTrue(all(
            coverage[item]["evidence_status"] == "missing"
            for item in COVERAGE_CATEGORIES
        ))
        gaps = [p for p in plans if p["test_type"] == "coverage_gap_followup"]
        self.assertEqual(len(gaps), len(COVERAGE_CATEGORIES))
        self.assertTrue(all(
            p["plan"]["safety_classification"] == "not_verifiable"
            for p in gaps
        ))

    def test_prohibited_actions_are_explicitly_excluded(self):
        boundaries = _safety_boundaries()
        prohibited = [item for item in boundaries if item["disposition"] == "prohibited"]
        self.assertGreaterEqual(len(prohibited), 4)
        self.assertTrue(any("OAuth consent" in item["action"] for item in prohibited))
        self.assertTrue(any("client-secret" in item["action"] for item in prohibited))
        self.assertTrue(any(item["disposition"] == "human_only" for item in boundaries))

    def test_conflicting_claim_is_never_marked_as_verified(self):
        plans, coverage, _ = build_test_plan(
            [claim(status="conflicting")], application_name="Example App"
        )
        self.assertEqual(coverage["oauth_flow"]["evidence_status"], "conflicting")
        reconciliation = [p for p in plans if p["test_type"] == "evidence_reconciliation"]
        self.assertEqual(len(reconciliation), 1)
        self.assertEqual(reconciliation[0]["plan"]["safety_classification"], "read_only")

    def test_contract_version_is_stable(self):
        self.assertEqual(OUTPUT_CONTRACT, "test_planning.output.v1")



class TestPlanningAgentIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_proposals_are_validated_persisted_and_only_annotate_safe_plans(self):
        lease = WorkerLease(
            run_id=uuid4(),
            investigation_id=uuid4(),
            run_number=1,
            execution_mode="initial",
            lease_generation=1,
            lease_expires_at=datetime.now(timezone.utc),
            lease_capability="b" * 64,
        )
        evidence_claim = claim()
        calls = []

        async def agent_client(agent_name, context):
            calls.append((agent_name, context))
            return {
                "contract_version": "agent.output.v1",
                "agent_name": "test_planner",
                "status": "completed",
                "result": {
                    "proposals": [{
                        "objective": "Recheck the documented authorization flow",
                        "rationale": "The evidence claim is verified",
                        "source_claim_ids": [evidence_claim["claim_id"]],
                        "suggested_execution_mode": "read_only_browser",
                        "expected_observation": "The official page still describes the flow",
                    }],
                    "omitted_checks": [],
                },
                "limitations": [],
                "review_questions": [],
            }

        stage = TestPlanningStage(object(), agent_client=agent_client)
        snapshot = {
            "application_id": uuid4(),
            "canonical_name": "Example App",
            "canonical_domain": "example.test",
            "evidence_stage_run_id": uuid4(),
            "trace_id": uuid4(),
            "input_error": None,
            "unvalidated_claim_count": 0,
        }
        stage._begin_stage = lambda _lease: (
            snapshot, uuid4(), 1, datetime.now(timezone.utc), uuid4(),
            None, [evidence_claim],
        )
        persisted = {}
        stage._persist_result = lambda *args: persisted.update({
            "plans": args[6],
            "output": args[7],
            "stage_status": args[8],
        })

        result = await stage.execute(lease)

        self.assertEqual(result.status, "completed")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "test_planner")
        self.assertEqual(persisted["stage_status"], "completed")
        self.assertEqual(persisted["output"]["agent_assessment"]["status"], "completed")
        self.assertTrue(any(
            item["plan"].get("agent_suggestions")
            for item in persisted["plans"]
        ))
        self.assertTrue(all(
            item["plan"]["safety_classification"] in {"read_only", "human_only", "not_verifiable"}
            for item in persisted["plans"]
        ))


if __name__ == "__main__":
    unittest.main()


class CompactPlanTests(unittest.TestCase):
    def test_claims_on_one_page_share_one_readable_check(self):
        first = claim()
        second = claim(key="scope.read", claim_type="scope_permission", text="Request the read scope.")
        second["source_refs"][0]["source_url"] = first["source_refs"][0]["source_url"]
        first["plain_summary"] = "Use the authorization code flow."
        plans, coverage, _ = build_test_plan([first, second], application_name="Example App")
        docs = [p for p in plans if p["test_type"] == "documentation_verification"]
        self.assertEqual(len(docs), 1)
        self.assertEqual(set(docs[0]["plan"]["source_claim_ids"]), {first["claim_id"], second["claim_id"]})
        self.assertIn("Re-check 2 documented requirements", docs[0]["test_name"])
        self.assertNotIn("scope.read", " ".join(p["test_name"] for p in plans))
        self.assertIn(docs[0]["test_run_id"], coverage["oauth_flow"]["planned_test_ids"])

    def test_documented_authorize_endpoint_gets_a_harmless_probe(self):
        from urllib.parse import parse_qs, urlsplit
        item = claim(text="Redirect users to https://example.com/oauth/authorize.")
        item["claim_value"] = "https://example.com/oauth/authorize"
        plans, _, _ = build_test_plan([item], application_name="Example App")
        probes = [p for p in plans if p["test_type"] == "endpoint_probe"]
        self.assertEqual(len(probes), 1)
        plan = probes[0]["plan"]
        self.assertEqual(plan["execution_owner"], "agent")
        self.assertEqual(plan["safety_classification"], "read_only")
        query = parse_qs(urlsplit(plan["probe_url"]).query)
        self.assertEqual(query["client_id"], ["oauth-guide-probe-invalid-client"])
        self.assertNotIn("state", query)

    def test_token_endpoint_is_never_probed(self):
        item = claim()
        item["claim_value"] = "https://example.com/oauth/token"
        plans, _, _ = build_test_plan([item], application_name="Example App")
        self.assertFalse(any(p["test_type"] == "endpoint_probe" for p in plans))

    def test_configuration_checks_are_grouped_by_topic(self):
        a = claim(claim_type="redirect_uri", key="redirect.a", text="Callback must match.")
        b = claim(claim_type="redirect_uri", key="redirect.b", text="Up to 10 callbacks.")
        plans, _, _ = build_test_plan([a, b], application_name="Example App")
        human = [p for p in plans if p["test_type"] == "provider_configuration_review"]
        self.assertEqual(len(human), 1)
        self.assertIn("redirect", human[0]["test_name"])

    def test_agent_human_checks_replace_generic_console_checks(self):
        from oauth_investigation_api.worker.specialized_agent_contracts import TestProposal
        from oauth_investigation_api.worker.test_planning import apply_agent_human_checks
        a = claim(claim_type="redirect_uri", key="redirect.a", text="Callback must match.")
        plans, _, _ = build_test_plan([a], application_name="Example App")
        proposal = TestProposal(
            objective="Compare registered redirect URIs with the client's, including the port",
            rationale="Exact match including port is required",
            source_claim_ids=[a["claim_id"]],
            suggested_execution_mode="human_review",
            expected_observation="Every redirect URI matches exactly",
        )
        updated = apply_agent_human_checks(plans, [proposal], application_name="Example App")
        human = [p for p in updated if p["test_type"] == "provider_configuration_review"]
        self.assertEqual(len(human), 1)
        self.assertEqual(human[0]["plan"]["proposed_by"], "test_planner_agent")
        self.assertEqual(human[0]["plan"]["execution_owner"], "human")
