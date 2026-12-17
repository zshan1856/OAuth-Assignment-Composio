from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4
import unittest

from oauth_investigation_api.worker.guide_composition import (
    GuideCompositionError, build_composer_context, compose_guide, _source_type,
    _mandatory_limitations,
    _pipeline_notes,
    _merge_mandatory_limitations,
    _fill_portal_urls,
    MAX_GUIDE_LIMITATIONS,
)
from oauth_investigation_api.worker.guide_composition_contract import (
    ApplicationIdentity, BrowserTestRecord, EvidenceClaimRecord, EvidenceReference,
    GuideCompositionInput, GuideSourceRecord, UpstreamStage,
)
from oauth_investigation_api.worker.guide_composition_models import (
    BACKEND_OWNED_FIELDS, GuideComposerDraft, load_guide_schema,
)


def snapshot() -> GuideCompositionInput:
    run_id, investigation_id, app_id = uuid4(), uuid4(), uuid4()
    stage_ids = {
        name: uuid4() for name in (
            "application_resolution", "documentation_discovery", "managed_oauth_lookup",
            "evidence_extraction", "test_planning", "browser_execution",
        )
    }
    app = ApplicationIdentity(
        application_id=app_id, canonical_name="Example App", canonical_domain="example.com",
        website_url="https://example.com", developer_url="https://example.com/developers",
    )
    source_id = uuid4()
    source = GuideSourceRecord(
        id=source_id, investigation_id=investigation_id, run_id=run_id,
        stage_run_id=stage_ids["documentation_discovery"],
        stage_name="documentation_discovery", source_url="https://example.com/oauth",
        canonical_url="https://example.com/oauth", title="OAuth setup",
        source_authority="official", retrieval_status="retrieved",
        retrieved_at=datetime.now(timezone.utc), content_hash="a" * 64,
        content_excerpt="OAuth applications must use an exact redirect URI.",
        metadata={"document_category": "oauth_setup"},
    )
    claim_id = uuid4()
    claim = EvidenceClaimRecord(
        id=claim_id, investigation_id=investigation_id, run_id=run_id,
        stage_run_id=stage_ids["evidence_extraction"], claim_key="redirect_uri.exact",
        claim_text="Redirect URIs must match exactly.",
        evidence_level="official_documentation", confidence="high", verification="verified",
        source_refs=[EvidenceReference(
            source_id=source_id, source_url=source.source_url, source_title=source.title,
            content_hash=source.content_hash, quote="exact redirect URI", support_type="direct",
        )],
        metadata={
            "contract_version": "evidence_extraction.output.v1",
            "claim_type": "redirect_uri",
            "evidence_status": "verified",
        },
    )
    test = BrowserTestRecord(
        id=uuid4(), investigation_id=investigation_id, run_id=run_id,
        stage_run_id=stage_ids["test_planning"], test_name="Check redirect URI guidance",
        test_type="documentation_verification", status="planned",
        test_plan={
            "description": "Check public redirect URI instructions.",
            "source_claim_ids": [str(claim_id)],
        },
        execution_result={}, assertions=[], artifacts=[], browser_metadata={},
    )
    application_payload = {
        "application_id": str(app_id),
        "canonical_name": "Example App",
        "canonical_domain": "example.com",
    }
    outputs = {
        "application_resolution": {
            "contract_version": "application_resolution.output.v1",
            "resolution_status": "resolved",
            "application_id": str(app_id),
            "canonical_application": {
                "canonical_name": "Example App",
                "canonical_domain": "example.com",
                "website_url": "https://example.com",
                "developer_url": "https://example.com/developers",
            },
        },
        "documentation_discovery": {
            "contract_version": "documentation_discovery.output.v1",
            "discovery_status": "completed",
            "application": application_payload,
            "sources": [{
                "source_id": str(source_id),
                "url": source.source_url,
                "canonical_url": source.canonical_url,
                "title": source.title,
                "authority": "official",
                "retrieval_status": "retrieved",
                "content_hash": source.content_hash,
            }],
            "limitations": [],
        },
        "managed_oauth_lookup": {
            "contract_version": "managed_oauth_lookup.output.v1",
            "lookup_status": "supported",
            "application": application_payload,
            "toolkit": {"slug": "example", "name": "Example", "managed_auth_schemes": ["oauth2"]},
            "provider_side_oauth_setup_required": True, "limitations": [],
            "sources": [],
        },
        "evidence_extraction": {
            "contract_version": "evidence_extraction.output.v1",
            "extraction_status": "completed",
            "coverage": {
                "redirect_uri": {"status": "found", "summary": "Exact URI requirement found.", "source_ids": [str(source_id)]},
                "approval": {"status": "missing", "summary": "No approval requirement was established.", "source_ids": []},
            },
            "application": {
                "application_id": str(app_id), "canonical_name": "Example App",
                "canonical_domain": "example.com",
            },
            "claims": [{
                "claim_id": str(claim_id), "claim_key": "redirect_uri.exact",
                "claim_text": claim.claim_text, "claim_type": "redirect_uri",
                "evidence_status": "verified", "contradiction_group": None,
                "evidence_level": "official_documentation", "confidence": "high",
                "verification": "verified",
                "source_refs": [{
                    "source_id": str(source_id), "source_url": source.source_url,
                    "source_title": source.title,
                    "content_hash": source.content_hash, "quote": "exact redirect URI",
                    "location": None, "support_type": "direct",
                }],
            }],
        },
        "test_planning": {
            "contract_version": "test_planning.output.v1", "planning_status": "completed",
            "evidence_extraction": {
                "stage_run_id": str(stage_ids["evidence_extraction"]),
                "contract_version": "evidence_extraction.output.v1",
            },
            "tests": [{
                "test_run_id": str(test.id), "test_name": test.test_name,
                "test_type": test.test_type, "plan": test.test_plan,
            }],
        },
        "browser_execution": {
            "contract_version": "browser_execution.output.v1", "execution_status": "partial",
            "test_planning": {
                "stage_run_id": str(stage_ids["test_planning"]),
                "contract_version": "test_planning.output.v1",
            },
            "tests": [{
                "test_run_id": str(test.id), "status": "planned",
                "test_name": test.test_name, "test_type": test.test_type,
                "execution_result": {}, "assertions": [], "artifacts": [],
                "browser_metadata": {},
            }],
        },
    }
    stages = [
        UpstreamStage(
            run_id=run_id, stage_name=name, stage_run_id=stage_ids[name],
            attempt_number=1, status="completed",
            output_json=output,
        )
        for name, output in outputs.items()
    ]
    return GuideCompositionInput(
        investigation_id=investigation_id, run_id=run_id, application=app,
        scenario_input={"scenario_key": "basic_oauth", "environment": "development"},
        stages=stages, sources=[source], claims=[claim], tests=[test],
    )


def snapshot_for_run(run_id, investigation_id):
    base = snapshot()
    return base.model_copy(update={
        "run_id": run_id,
        "investigation_id": investigation_id,
        "stages": [
            item.model_copy(update={"run_id": run_id}) for item in base.stages
        ],
        "sources": [
            item.model_copy(update={"run_id": run_id, "investigation_id": investigation_id})
            for item in base.sources
        ],
        "claims": [
            item.model_copy(update={"run_id": run_id, "investigation_id": investigation_id})
            for item in base.claims
        ],
        "tests": [
            item.model_copy(update={"run_id": run_id, "investigation_id": investigation_id})
            for item in base.tests
        ],
    })


def draft() -> dict:
    return {
        "overview": {
            "summary": "Configure OAuth using the provider's documented process.",
            "difficulty": "unknown",
            "difficulty_reasons": [],
        },
        "estimates": {
            "setup_effort": {
                "minimum_hours": None, "maximum_hours": None,
                "basis": "not_verified", "assumptions": [],
            },
            "approval_wait": {
                "minimum_days": None, "maximum_days": None,
                "status": "unknown", "basis": "not_verified", "notes": [],
            },
        },
        "prerequisites": [],
        "oauth_configuration": {
            "supported_flows": [], "redirect_uri_requirements": [],
            "required_scopes": [], "optional_scopes": [], "credentials_required": [],
        },
        "setup_steps": [],
        "approval": {
            "required": None, "status": "unknown", "review_stages": [],
            "requirements": [], "possible_rejection_reasons": [], "recovery_actions": [],
        },
        "blockers": [],
        "agent_vs_human": {
            "agent_can_do": [], "agent_can_assist": [], "human_required": [],
        },
        "limitations": [],
    }


class GuideCompositionTests(unittest.IsolatedAsyncioTestCase):
    async def test_supported_flow_without_claim_keys_is_allowed_as_unverified(self):
        async def composer(_context, _schema):
            value = draft()
            value["oauth_configuration"]["supported_flows"] = [{
                "flow": "authorization_code",
                "supported": True,
                "description": "Use the authorization code flow.",
                "conditions": [],
                "evidence_claim_keys": [],
            }]
            return value

        result = await compose_guide(snapshot(), composer)
        flows = result["guide_json"]["oauth_configuration"]["supported_flows"]
        self.assertEqual(flows[0]["evidence_claim_keys"], [])

    async def test_fabricated_claim_key_is_repaired_or_removed_never_published(self):
        calls = []

        async def composer(context, _schema):
            calls.append(context)
            value = draft()
            value["oauth_configuration"]["supported_flows"] = [{
                "flow": "authorization_code",
                "supported": True,
                "description": "Use the authorization code flow.",
                "conditions": [],
                "evidence_claim_keys": ["claim-that-does-not-exist", "redirect_uri.exact"],
            }]
            return value

        result = await compose_guide(snapshot(), composer)
        flows = result["guide_json"]["oauth_configuration"]["supported_flows"]
        self.assertEqual(flows[0]["evidence_claim_keys"], ["redirect_uri.exact"])
        self.assertNotIn("claim-that-does-not-exist", str(result["guide_json"]))
        self.assertIn("repair_feedback", calls[1])
        self.assertEqual(result["generation"]["quality_gate"]["unknown_claim_keys_removed"], 1)

    async def test_approval_requirement_without_claim_keys_is_not_rejected_for_support(self):
        async def composer(_context, _schema):
            value = draft()
            value["approval"]["requirements"] = [{
                "requirement": "Provider review is required.",
                "description": "Submit the application for provider review.",
                "evidence_claim_keys": [],
            }]
            return value

        # This fixture entry is not schema-complete, so composition still
        # fails, but no longer because claim support is missing.
        with self.assertRaises(GuideCompositionError) as raised:
            await compose_guide(snapshot(), composer)
        self.assertNotEqual(str(raised.exception), "composer_material_support_missing")

    async def test_blocker_without_claim_keys_is_allowed_as_unverified(self):
        async def composer(_context, _schema):
            value = draft()
            value["blockers"] = [{
                "blocker_key": "provider_approval",
                "title": "Provider approval",
                "description": "Provider approval is required.",
                "severity": "high",
                "likelihood": "high",
                "affected_stage": "approval",
                "resolution": "Submit the provider application.",
                "responsible_party": "developer",
                "evidence_claim_keys": [],
            }]
            return value

        result = await compose_guide(snapshot(), composer)
        self.assertEqual(result["guide_json"]["blockers"][0]["evidence_claim_keys"], [])

    def test_source_document_categories_map_to_frozen_guide_enum(self):
        allowed = set(
            load_guide_schema()["properties"]["sources"]["items"]["properties"]["source_type"]["enum"]
        )
        cases = {
            "developer_overview": "developer_portal",
            "oauth_setup": "oauth_documentation",
            "provider_configuration": "oauth_documentation",
            "application_registration": "developer_portal",
            "approval_and_verification": "approval_documentation",
            "api_reference": "api_reference",
            "security_policy": "security_policy",
            "pricing_documentation": "pricing_documentation",
        }
        source = snapshot().sources[0]
        for category, expected in cases.items():
            mapped = _source_type(
                source.model_copy(update={"metadata": {"document_category": category}})
            )
            self.assertEqual(mapped, expected)
            self.assertIn(mapped, allowed)

    def test_composer_context_uses_reconciled_snapshot(self):
        context = build_composer_context(snapshot())
        self.assertEqual(context["application"]["canonical_name"], "Example App")
        self.assertEqual(context["managed_auth"]["availability"], "available")
        self.assertEqual(context["claims"][0]["claim_text"], "Redirect URIs must match exactly.")

    async def test_composition_injects_backend_fields_and_validates_complete_guide(self):
        calls = []

        async def composer(context, schema):
            calls.append((context, schema))
            return draft()

        result = await compose_guide(
            snapshot(), composer,
            generated_at=datetime(2026, 12, 7, tzinfo=timezone.utc),
        )
        # The bare draft fails the usefulness gate, so one repair call is made.
        self.assertEqual(len(calls), 2)
        self.assertNotIn("repair_feedback", calls[0][0])
        self.assertIn("repair_feedback", calls[1][0])
        self.assertFalse(result["generation"]["quality_gate"]["repair_applied"])
        guide = result["guide_json"]
        self.assertEqual(result["contract_version"], "guide_composition.output.v1")
        self.assertEqual(set(guide), set(GuideComposerDraft.model_fields) | set(BACKEND_OWNED_FIELDS))
        self.assertEqual(guide["application"]["name"], "Example App")
        self.assertEqual(guide["managed_auth"]["availability"], "available")
        self.assertEqual(guide["readiness"]["evidence_coverage"], "partial")
        self.assertEqual(guide["testing"]["checks_performed"], [])
        self.assertEqual(len(guide["testing"]["checks_not_performed"]), 1)
        self.assertIn("planned but not executed", guide["testing"]["checks_not_performed"][0]["reason"])

    async def test_guide_preserves_claim_to_test_provenance(self):
        original = snapshot()
        test = original.tests[0]
        completed_at = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
        execution_result = {"summary": "The cited excerpt was visible."}
        assertions = [{"status": "passed", "check": "quote_visible"}]
        completed_test = test.model_copy(update={
            "status": "completed",
            "execution_result": execution_result,
            "assertions": assertions,
            "completed_at": completed_at,
        })
        stages = []
        for stage in original.stages:
            if stage.stage_name == "browser_execution":
                output = {
                    **stage.output_json,
                    "execution_status": "completed",
                    "tests": [{
                        "test_run_id": str(test.id),
                        "status": "completed",
                        "test_name": test.test_name,
                        "test_type": test.test_type,
                        "execution_result": execution_result,
                        "assertions": assertions,
                        "artifacts": [],
                        "browser_metadata": {},
                    }],
                }
                stages.append(stage.model_copy(update={"output_json": output}))
            else:
                stages.append(stage)
        current = original.model_copy(update={
            "tests": [completed_test],
            "stages": stages,
        })

        async def composer(_context, _schema):
            return draft()

        result = await compose_guide(current, composer)
        guide = result["guide_json"]
        self.assertEqual(guide["evidence_summary"][0]["test_run_ids"], [str(test.id)])
        self.assertEqual(
            guide["testing"]["checks_performed"][0]["evidence_claim_keys"],
            ["redirect_uri.exact"],
        )
        self.assertEqual(
            datetime.fromisoformat(
                guide["metadata"]["last_verified_at"].replace("Z", "+00:00")
            ),
            completed_at,
        )

    async def test_upstream_limitations_are_retained_in_final_guide(self):
        original = snapshot()
        stages = [
            stage.model_copy(update={
                "output_json": {
                    **stage.output_json,
                    "limitations": ["The provider documentation excerpt was truncated."],
                }
            }) if stage.stage_name == "documentation_discovery" else stage
            for stage in original.stages
        ]
        current = original.model_copy(update={"stages": stages})

        async def composer(context, schema):
            return draft()

        result = await compose_guide(current, composer)
        descriptions = [item["description"] for item in result["guide_json"]["limitations"]]
        self.assertIn("The provider documentation excerpt was truncated.", descriptions)

    async def test_backend_upstream_limitation_severity_overrides_model_duplicate(self):
        original = snapshot()
        stages = [
            stage.model_copy(update={
                "output_json": {
                    **stage.output_json,
                    "limitations": ["The provider documentation excerpt was truncated."],
                }
            }) if stage.stage_name == "documentation_discovery" else stage
            for stage in original.stages
        ]
        current = original.model_copy(update={"stages": stages})

        async def composer(_context, _schema):
            result = draft()
            result["limitations"] = [{
                "limitation_key": "model-authored",
                "category": "other",
                "description": "The provider documentation excerpt was truncated.",
                "severity": "low",
                "related_claim_keys": [],
                "recommended_next_action": "Review the source.",
            }]
            return result

        result = await compose_guide(current, composer)
        limitation = next(
            item for item in result["guide_json"]["limitations"]
            if item["description"] == "The provider documentation excerpt was truncated."
        )
        self.assertEqual(limitation["category"], "documentation_gap")
        self.assertEqual(limitation["severity"], "medium")

    async def test_ambiguous_managed_oauth_does_not_block_guide_composition(self):
        original = snapshot()
        stages = [
            stage.model_copy(update={
                "output_json": {
                    **stage.output_json,
                    "lookup_status": "ambiguous",
                    "toolkit": None,
                    "provider_side_oauth_setup_required": None,
                    "limitations": ["Composio could not confirm a unique managed OAuth match."],
                }
            }) if stage.stage_name == "managed_oauth_lookup" else stage
            for stage in original.stages
        ]
        current = original.model_copy(update={"stages": stages})

        async def composer(context, schema):
            return draft()

        result = await compose_guide(current, composer)
        self.assertEqual(result["composition_status"], "completed")
        self.assertEqual(result["guide_json"]["managed_auth"]["lookup_status"], "partial")
        self.assertEqual(result["guide_json"]["managed_auth"]["availability"], "unknown")
        self.assertTrue(result["guide_json"]["limitations"])


    def test_nested_agent_failures_are_pipeline_notes_not_user_limitations(self):
        original = snapshot()
        stages = [
            stage.model_copy(update={
                "output_json": {
                    **stage.output_json,
                    "agent_assessment": {
                        "status": "unavailable",
                        "failure_code": "specialized_agent_transport_error",
                        "limitations": ["test_planner_agent_unavailable"],
                    },
                },
            }) if stage.stage_name == "test_planning" else stage
            for stage in original.stages
        ]
        current = original.model_copy(update={"stages": stages})
        limitations = _mandatory_limitations(current)
        descriptions = [item["description"] for item in limitations]
        self.assertFalse(any("specialized_agent_transport_error" in item for item in descriptions))
        self.assertNotIn("test_planner_agent_unavailable", descriptions)
        notes = _pipeline_notes(current)
        self.assertTrue(any("specialized_agent_transport_error" in item for item in notes))
        self.assertIn("test_planning: test_planner_agent_unavailable", notes)

    async def test_composer_cannot_supply_backend_owned_sections(self):
        async def composer(context, schema):
            return {**draft(), "application": {"name": "forged"}}

        with self.assertRaises(GuideCompositionError):
            await compose_guide(snapshot(), composer)

    async def test_snapshot_is_revalidated_before_model_generation(self):
        invalid = snapshot().model_copy(update={"claims": []})
        called = False

        async def composer(context, schema):
            nonlocal called
            called = True
            return draft()

        with self.assertRaises(GuideCompositionError):
            await compose_guide(invalid, composer)
        self.assertFalse(called)


class GuideQualityDefaultsTests(unittest.IsolatedAsyncioTestCase):
    async def _guide(self, current=None, composed=None):
        async def composer(context, schema):
            return composed or draft()
        result = await compose_guide(
            current or snapshot(), composer,
            generated_at=datetime(2026, 12, 12, tzinfo=timezone.utc),
        )
        return result["guide_json"]

    async def test_empty_description_assumes_default_web_app_scenario(self):
        guide = await self._guide()
        scenario = guide["scenario"]
        self.assertTrue(scenario["assumed"])
        self.assertEqual(scenario["scenario_key"], "default_third_party_web_app")
        self.assertEqual(scenario["environment"], "production")
        self.assertIn("Example App", scenario["description"])

    async def test_submitted_description_is_kept_and_not_assumed(self):
        current = snapshot()
        current = current.model_copy(update={"scenario_input": {
            "description": "Sync calendar events for our users. Read only.",
        }})
        guide = await self._guide(current)
        self.assertFalse(guide["scenario"]["assumed"])
        self.assertEqual(guide["scenario"]["title"], "Sync calendar events for our users.")
        self.assertEqual(guide["scenario"]["description"], "Sync calendar events for our users. Read only.")

    async def test_readiness_is_scored_from_snapshot(self):
        guide = await self._guide()
        readiness = guide["readiness"]
        self.assertEqual(readiness["assessment_status"], "assessed")
        self.assertIsInstance(readiness["score"], int)
        self.assertEqual(
            readiness["score"], sum(item["points"] for item in readiness["score_explanation"])
        )
        self.assertEqual(len(readiness["score_explanation"]), 4)

    def test_composer_context_carries_estimation_instructions(self):
        context = build_composer_context(snapshot())
        joined = " ".join(context["instructions"])
        self.assertIn("Difficulty rubric", joined)
        self.assertIn("scenario.assumed", joined)

    async def test_effort_is_derived_from_step_minutes_when_model_leaves_it_empty(self):
        composed = draft()
        composed["setup_steps"] = [
            {
                "step_number": 1, "step_key": "register", "title": "Register the app",
                "description": "Create the OAuth app.", "action_type": "application_creation",
                "responsible_party": "human", "required": True, "estimated_minutes": 30,
                "portal_url": None, "instructions": ["Open the developer settings."],
                "expected_outcome": "An app exists.", "depends_on": [],
                "evidence_claim_keys": [], "warnings": [],
                "form_fields": [{"field": "Callback URL", "guidance": "Your HTTPS callback.", "required": True}],
            },
            {
                "step_number": 2, "step_key": "code", "title": "Implement the flow",
                "description": "Write the code.", "action_type": "other",
                "responsible_party": "agent_assisted", "required": True, "estimated_minutes": 90,
                "portal_url": None, "instructions": ["Add the callback route."],
                "expected_outcome": "Tokens are issued.", "depends_on": ["register"],
                "evidence_claim_keys": [], "warnings": [],
            },
        ]
        guide = await self._guide(composed=composed)
        effort = guide["estimates"]["setup_effort"]
        self.assertEqual(effort["minimum_hours"], 2.0)
        self.assertEqual(effort["maximum_hours"], 4.0)
        self.assertEqual(effort["basis"], "inferred")
        self.assertEqual(effort["confidence"], "low")
        self.assertEqual(guide["setup_steps"][0]["form_fields"][0]["field"], "Callback URL")

    async def test_new_optional_sections_round_trip(self):
        composed = draft()
        composed["overview"] = {
            **composed["overview"],
            "tldr": "Self-serve, about an hour, no review.",
            "difficulty_confidence": "medium",
            "recommended_path": {"approach": "either", "rationale": "Both work.", "evidence_claim_keys": []},
            "common_pitfalls": [{
                "pitfall_key": "port", "title": "Port mismatch", "description": "Ports must match.",
                "prevention": "Register the exact URI.", "severity": "high",
                "evidence_claim_keys": ["redirect_uri.exact"],
            }],
        }
        composed["oauth_configuration"] = {
            **composed["oauth_configuration"],
            "endpoints": [{"endpoint_type": "authorization", "url": "https://example.com/oauth/authorize",
                           "http_method": "GET", "notes": [], "evidence_claim_keys": []}],
            "pkce": {"support": "supported", "notes": [], "evidence_claim_keys": []},
            "app_types": [], "token_behavior": [],
        }
        guide = await self._guide(composed=composed)
        self.assertEqual(guide["overview"]["recommended_path"]["approach"], "either")
        self.assertEqual(guide["oauth_configuration"]["pkce"]["support"], "supported")
        self.assertEqual(guide["overview"]["common_pitfalls"][0]["severity"], "high")


class UsefulnessGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_repair_draft_is_used_when_it_fixes_issues(self):
        calls = []

        async def composer(context, schema):
            calls.append(context)
            composed = draft()
            if "repair_feedback" in context:
                composed["overview"] = {**composed["overview"], "tldr": "Self-serve; about an hour; no review documented."}
            return composed

        result = await compose_guide(snapshot(), composer, generated_at=datetime(2026, 12, 12, tzinfo=timezone.utc))
        gate = result["generation"]["quality_gate"]
        self.assertTrue(gate["repair_applied"])
        self.assertTrue(any("tldr" in issue for issue in gate["issues_before_repair"]))
        self.assertEqual(result["guide_json"]["overview"]["tldr"], "Self-serve; about an hour; no review documented.")

    def test_gate_flags_clarify_scenario_steps_and_unknown_estimates(self):
        from oauth_investigation_api.worker.guide_composition import guide_usefulness_issues
        composed = draft()
        composed["blockers"] = [{"title": "Integration scenario is unspecified", "description": ""}]
        issues = guide_usefulness_issues(composed, claim_count=10)
        joined = " ".join(issues)
        self.assertIn("clarify the scenario", joined)
        self.assertIn("difficulty is unknown", joined)
        self.assertIn("fewer than three steps", joined)


def _with_evidence_limitations(base: GuideCompositionInput, notes: list[str]) -> GuideCompositionInput:
    stages = [
        stage.model_copy(update={"output_json": {**stage.output_json, "limitations": notes}})
        if stage.stage_name == "evidence_extraction" else stage
        for stage in base.stages
    ]
    return base.model_copy(update={"stages": stages})


class LimitationMergeTests(unittest.TestCase):
    def _composer_limitation(self, description: str, category: str = "documentation_gap") -> dict:
        return {
            "limitation_key": description[:20], "category": category, "description": description,
            "severity": "medium", "related_claim_keys": [],
            "recommended_next_action": "Check the official documentation.",
        }

    def test_backend_item_covered_by_composer_is_not_repeated(self):
        current = _with_evidence_limitations(snapshot(), [
            "The supplied OAuth app excerpts do not establish a client-secret requirement or a token-exchange endpoint.",
        ])
        merged = _merge_mandatory_limitations({"limitations": [self._composer_limitation(
            "The OAuth App excerpts do not establish the client-secret requirement or token endpoint.",
        )]}, current)
        self.assertEqual(len(merged["limitations"]), 1)

    def test_statement_that_says_there_is_no_conflict_is_dropped(self):
        current = _with_evidence_limitations(snapshot(), [
            "The Enterprise Server limit is not treated as conflicting with the cloud documentation.",
        ])
        merged = _merge_mandatory_limitations({"limitations": []}, current)
        self.assertEqual(merged["limitations"], [])

    def test_approval_note_skipped_when_composer_covers_approval(self):
        current = _with_evidence_limitations(snapshot(), [
            "The excerpts do not establish a required OAuth app review step.",
        ])
        merged = _merge_mandatory_limitations({"limitations": [self._composer_limitation(
            "Approval policy is not documented for this scenario.", "provider_policy_uncertainty",
        )]}, current)
        self.assertEqual(len(merged["limitations"]), 1)

    def test_new_backend_items_are_added_up_to_the_cap(self):
        notes = [
            "Rate limits for token refresh are undocumented.",
            "Webhook signing secrets rotation is unclear.",
            "Enterprise tenants may restrict third-party consent.",
            "Sandbox environment availability varies by plan.",
            "Scope names changed between API versions.",
            "Mobile deep-link redirects lack guidance.",
            "Revocation endpoint behaviour is ambiguous.",
        ]
        current = _with_evidence_limitations(snapshot(), notes)
        composer = [self._composer_limitation(f"Composer topic {word} unrelated." ) for word in ("one", "two")]
        merged = _merge_mandatory_limitations({"limitations": composer}, current)
        self.assertEqual(len(merged["limitations"]), MAX_GUIDE_LIMITATIONS)
        self.assertEqual(merged["limitations"][:2], composer)


class PortalUrlFallbackTests(unittest.TestCase):
    def test_step_without_portal_gets_official_source_of_its_evidence(self):
        filled = _fill_portal_urls({"setup_steps": [
            {"title": "Register", "evidence_claim_keys": ["redirect_uri.exact"], "portal_url": None},
            {"title": "Keep", "evidence_claim_keys": [], "portal_url": "https://example.com/console"},
            {"title": "Unknown", "evidence_claim_keys": ["missing"], "portal_url": None},
        ]}, snapshot())
        steps = filled["setup_steps"]
        self.assertEqual(steps[0]["portal_url"], "https://example.com/oauth")
        self.assertEqual(steps[1]["portal_url"], "https://example.com/console")
        # No official page for its evidence: falls back to the developer docs page.
        self.assertEqual(steps[2]["portal_url"], "https://example.com/developers")


class DeveloperVoiceTests(unittest.TestCase):
    def test_pipeline_wording_is_rewritten(self):
        from oauth_investigation_api.worker.guide_composition import _developer_voice
        self.assertEqual(
            _developer_voice("Assuming the supplied production, multi-tenant web-app scenario, use X."),
            "For the production, multi-tenant web-app scenario, use X.",
        )
        self.assertEqual(
            _developer_voice("The supplied evidence does not establish token endpoints."),
            "The available official documentation does not establish token endpoints.",
        )
        self.assertEqual(
            _developer_voice({"a": ["No supplied source establishes callback rules."], "b": "user_supplied"}),
            {"a": ["No official documentation establishes callback rules."], "b": "user_supplied"},
        )

    def test_well_known_metadata_is_never_a_step_link(self):
        from oauth_investigation_api.worker.guide_composition import _fill_portal_urls
        filled = _fill_portal_urls({"setup_steps": [
            {"title": "Register", "evidence_claim_keys": [], "portal_url": "https://example.com/.well-known/openid-configuration"},
        ]}, snapshot())
        self.assertEqual(filled["setup_steps"][0]["portal_url"], "https://example.com/developers")


class DeveloperVoiceSentenceTests(unittest.TestCase):
    def test_counted_supplied_sources_and_sentence_start(self):
        from oauth_investigation_api.worker.guide_composition import _developer_voice
        self.assertEqual(
            _developer_voice("One supplied source has a failed retrieval."),
            "One official source has a failed retrieval.",
        )
        self.assertTrue(
            _developer_voice("Use the token. The supplied excerpt is short.").startswith("Use the token. The ")
        )


class ExampleScopeTests(unittest.TestCase):
    def _with_scope_claims(self, values):
        snap = snapshot()
        base = snap.claims[0]
        claims = [
            base.model_copy(update={
                "id": uuid4(), "claim_key": f"scope.{index}",
                "claim_text": f"Scope claim {index}.",
                "metadata": {**base.metadata, "claim_type": "scope_permission", "claim_value": value},
            })
            for index, value in enumerate(values)
        ]
        return snap.model_copy(update={"claims": [*snap.claims, *claims]})

    def test_empty_scope_lists_get_documented_examples(self):
        from oauth_investigation_api.worker.guide_composition import _fill_example_scopes
        snap = self._with_scope_claims(["chat:write, channels:read", "chat:write", "30 days", "openid"])
        filled = _fill_example_scopes(
            {"oauth_configuration": {"required_scopes": [], "optional_scopes": []}}, snap,
        )
        scopes = filled["oauth_configuration"]["optional_scopes"]
        self.assertEqual([item["scope"] for item in scopes], ["chat:write", "channels:read", "openid"])
        self.assertEqual(scopes[0]["evidence_claim_keys"], ["scope.0"])
        self.assertIn("Example scope", scopes[0]["purpose"])
        self.assertEqual(filled["oauth_configuration"]["required_scopes"], [])

    def test_composer_scopes_are_kept(self):
        from oauth_investigation_api.worker.guide_composition import _fill_example_scopes
        draft = {"oauth_configuration": {"required_scopes": [{"scope": "repo"}], "optional_scopes": []}}
        self.assertIs(_fill_example_scopes(draft, self._with_scope_claims(["user"])), draft)


class AppNameAndNoiseTests(unittest.TestCase):
    def test_domain_suffix_is_dropped_from_brand_names(self):
        from oauth_investigation_api.worker.official_identity import (
            display_application_name, strip_domain_suffix,
        )
        self.assertEqual(strip_domain_suffix("Calendly.com", "calendly.com"), "Calendly")
        self.assertEqual(strip_domain_suffix("Cal.com", "cal.com"), "Cal.com")
        self.assertEqual(strip_domain_suffix("github.com", "gitlab.com"), "github.com")
        self.assertEqual(display_application_name("Calendly", "Calendly.com", "calendly.com"), "Calendly")
        from oauth_investigation_api.worker.guide_composition import _display_name
        self.assertEqual(_display_name("Calendly.com"), "Calendly")

    def test_empty_agent_notes_are_not_limitations(self):
        from oauth_investigation_api.worker.guide_composition import _EMPTY_NOTE
        self.assertTrue(_EMPTY_NOTE.search("No outside sources or information were used."))
        self.assertTrue(_EMPTY_NOTE.search("None"))
        self.assertFalse(_EMPTY_NOTE.search("No official source documents the approval wait."))


class StepDependencyTests(unittest.TestCase):
    def test_invented_self_duplicate_and_forward_dependencies_are_dropped(self):
        from oauth_investigation_api.worker.guide_composition import _sanitize_step_dependencies
        cleaned = _sanitize_step_dependencies({"setup_steps": [
            {"step_key": "a", "depends_on": ["a", "c"]},
            {"step_key": "b", "depends_on": ["a", "a"]},
            {"step_key": "c", "depends_on": ["b", "callback_ready", "a"]},
        ]})
        self.assertEqual(
            [step["depends_on"] for step in cleaned["setup_steps"]],
            [[], ["a"], ["b", "a"]],
        )


class DisplayNameTests(unittest.TestCase):
    def test_lowercase_legacy_names_are_title_cased(self):
        from oauth_investigation_api.worker.guide_composition import _display_name
        self.assertEqual(_display_name("netflix"), "Netflix")
        self.assertEqual(_display_name("HubSpot"), "HubSpot")
        self.assertEqual(_display_name("X (formerly Twitter)"), "X (formerly Twitter)")
