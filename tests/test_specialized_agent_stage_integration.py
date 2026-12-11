from __future__ import annotations

import unittest
from datetime import datetime, timezone
from uuid import uuid4

from oauth_investigation_api.worker.application_resolution import (
    ApplicationResolutionStage,
    ResolutionExecution,
)
from oauth_investigation_api.worker.lease import WorkerLease


def make_lease():
    return WorkerLease(
        run_id=uuid4(),
        investigation_id=uuid4(),
        run_number=1,
        execution_mode="initial",
        lease_generation=1,
        lease_expires_at=datetime.now(timezone.utc),
        lease_capability="d" * 64,
    )


class ApplicationResolverAgentIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_proposal_is_validated_and_persisted_as_advisory_only(self):
        lease = make_lease()
        candidate_id = str(uuid4())
        snapshot = {
            "submitted_input": "Example",
            "submitted_url": None,
            "scenario_input": {"use_case": "team workspace"},
            "candidate_applications": [{
                "application_id": candidate_id,
                "canonical_name": "Example",
                "normalized_name": "example",
                "canonical_domain": "example.test",
                "aliases": [],
            }],
            "current_application_id": None,
            "review_response": None,
            "trace_id": uuid4(),
        }
        calls = []
        persisted = {}

        async def agent_client(agent_name, context):
            calls.append((agent_name, context))
            return {
                "contract_version": "agent.output.v1",
                "agent_name": "application_resolver",
                "status": "completed",
                "result": {
                    "selected_candidate_id": candidate_id,
                    "candidate_rationales": [{
                        "candidate_id": candidate_id,
                        "reason": "The supplied name and domain align",
                    }],
                    "ambiguity": "low",
                    "scenario_interpretation": "team workspace",
                },
                "limitations": [],
                "review_questions": [],
            }

        stage = ApplicationResolutionStage(object(), agent_client=agent_client)
        stage._read_snapshot = lambda _lease: snapshot

        def persist(_lease, _snapshot, _fetch_observation, verified_identity, assessment, _identity_diagnostics=None):
            persisted["verified_identity"] = verified_identity
            persisted["assessment"] = assessment
            return ResolutionExecution("needs_review", None, uuid4(), "identity_not_verified")

        stage._persist_resolution = persist
        result = await stage.execute(lease)

        self.assertEqual(result.status, "needs_review")
        self.assertIsNone(persisted["verified_identity"])
        self.assertEqual(persisted["assessment"]["status"], "completed")
        self.assertEqual(
            persisted["assessment"]["proposal"]["selected_candidate_id"],
            candidate_id,
        )
        self.assertEqual(calls[0][0], "application_resolver")

    async def test_agent_cannot_invent_candidate_or_change_deterministic_resolution(self):
        lease = make_lease()
        snapshot = {
            "submitted_input": "Example",
            "submitted_url": None,
            "scenario_input": {},
            "candidate_applications": [],
            "current_application_id": None,
            "review_response": None,
            "trace_id": uuid4(),
        }
        persisted = {}

        async def agent_client(_agent_name, _context):
            return {
                "contract_version": "agent.output.v1",
                "agent_name": "application_resolver",
                "status": "completed",
                "result": {
                    "selected_candidate_id": "invented-id",
                    "candidate_rationales": [],
                    "ambiguity": "none",
                    "scenario_interpretation": None,
                },
                "limitations": [],
                "review_questions": [],
            }

        stage = ApplicationResolutionStage(object(), agent_client=agent_client)
        stage._read_snapshot = lambda _lease: snapshot

        def persist(_lease, _snapshot, _fetch_observation, verified_identity, assessment, _identity_diagnostics=None):
            persisted["verified_identity"] = verified_identity
            persisted["assessment"] = assessment
            return ResolutionExecution("needs_review", None, uuid4(), "insufficient_identity_evidence")

        stage._persist_resolution = persist
        result = await stage.execute(lease)

        self.assertEqual(result.status, "needs_review")
        self.assertIsNone(persisted["verified_identity"])
        self.assertEqual(persisted["assessment"]["status"], "invalid")
        self.assertEqual(persisted["assessment"]["failure_code"], "agent_proposal_invalid")
        self.assertNotIn("proposal", persisted["assessment"])


if __name__ == "__main__":
    unittest.main()
