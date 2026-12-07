from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID, uuid4

import unittest

from oauth_investigation_api.worker.guide_composition import (
    GuideCompositionError,
    build_composer_context,
    compose_guide,
)
from oauth_investigation_api.worker.guide_composition_contract import (
    ApplicationIdentity,
    BrowserTestRecord,
    EvidenceClaimRecord,
    EvidenceReference,
    GuideCompositionInput,
    GuideSourceRecord,
    UpstreamStage,
)
from oauth_investigation_api.worker.guide_composition_models import (
    BACKEND_OWNED_FIELDS,
    GuideComposerDraft,
)


def _snapshot() -> GuideCompositionInput:
    run_id, investigation_id, app_id = uuid4(), uuid4(), uuid4()
    stage_ids = {name: uuid4() for name in (
        "application_resolution", "documentation_discovery", "managed_oauth_lookup",
        "evidence_extraction", "test_planning", "browser_execution",
    )}
    app = ApplicationIdentity(
        application_id=app_id, canonical_name="Example App", canonical_domain="example.com",
        website_url="https://example.com", developer_url="https://example.com/developers",
    )
    source_id = uuid4()
    excerpt = "OAuth applications must use an exact redirect URI."
    source = GuideSourceRecord(
        id=source_id, investigation_id=investigation_id, run_id=run_id,
        stage_run_id=stage_ids["documentation_discovery"],
        stage_name="documentation_discovery", source_url="https://example.com/oauth",
        canonical_url="https://example.com/oauth", title="OAuth setup",
        source_authority="official", retrieval_status="retrieved",
        retrieved_at=datetime.now(timezone.utc), content_hash="a"*64,
        content_excerpt=excerpt, metadata={"document_category":"oauth_setup"},
    )
    claim_id = uuid4()
    claim = EvidenceClaimRecord(
        id=claim_id, investigation_id=investigation_id, run_id=run_id,
        stage_run_id=stage_ids["evidence_extraction"], claim_key="redirect_uri.exact",
        claim_text="Redirect URIs must match exactly.", evidence_level="official_documentation",
        confidence="high", verification="verified",
        source_refs=[EvidenceReference(
            source_id=source_id, source_url=source.source_url, source_title=source.title,
            content_hash=source.content_hash, quote="exact redirect URI",
            support_type="direct",
        )],
    )
    test = BrowserTestRecord(
        id=uuid4(), investigation_id=investigation_id, run_id=run_id,
        stage_run_id=stage_ids["test_planning"], test_name="Check redirect URI guidance",
        test_type="documentation_verification", status="planned",
        test_plan={"description":"Check public redirect URI instructions.","source_claim_ids":[str(claim_id)]},
        execution_result={}, assertions=[], artifacts=[], browser_metadata={},
    )
    outputs = {
        "application_resolution": {},
        "documentation_discovery": {},
        "managed_oauth_lookup": {
            "contract_version":"managed_oauth_lookup.output.v1",
            "lookup_status":"supported",
            "toolkit":{"slug":"example","name":"Example","managed_auth_schemes":["oauth2"]},
            "provider_side_oauth_setup_required":True,"limitations":[],
        },
        "evidence_extraction": {
            "contract_version":"evidence_extraction.output.v1","extraction_status":"completed",
            "application":{"application_id":str(app_id),"canonical_name":"Example App","canonical_domain":"example.com"},
            "claims":[{
                "claim_id":str(claim_id),"claim_key":"redirect_uri.exact",
                "claim_text":claim.claim_text,"contradiction_group":None,
                "evidence_level":"official_documentation","confidence":"high","verification":"verified",
                "source_refs":[{
                    "source_id":str(source_id),"source_url":source.source_url,"content_hash":source.content_hash,
                    "quote":"exact redirect URI","location":None,"support_type":"direct",
                }],
            }],
        },
        "test_planning": {
            "contract_version":"test_planning.output.v1","planning_status":"completed",
            "evidence_extraction":{"stage_run_id":str(stage_ids["evidence_extraction"]),"contract_version":"evidence_extraction.output.v1"},
            "tests":[{
                "test_run_id":str(test.id),"test_name":test.test_name,"test_type":test.test_type,
                "plan":test.test_plan,
            }],
        },
        "browser_execution": {
            "contract_version":"browser_execution.output.v1","execution_status":"partial",
            "test_planning":{"stage_run_id":str(stage_ids["test_planning"]),"contract_version":"test_planning.output.v1"},
            "tests":[{
                "test_run_id":str(test.id),"status":"planned","test_name":test.test_name,
                "test_type":test.test_type,"execution_result":{},"assertions":[],"artifacts":[],
                "browser_metadata":{},
            }],
        },
    }
    stages = []
    for name, output in outputs.items():
        status = "completed"
        if name == "browser_execution":
            status = "needs_review"
        stages.append(UpstreamStage(
            run_id=run_id,stage_name=name,stage_run_id=stage_ids[name],
            attempt_number=1,status=status,output_json=output,
        ))
    return GuideCompositionInput(
        investigation_id=investigation_id,run_id=run_id,application=app,
        scenario_input={"scenario_key":"basic_oauth","environment":"development"},
        stages=stages,sources=[source],claims=[claim],tests=[test],
    )


def _draft() -> dict:
    return {
        "overview": {"summary":"Configure OAuth using the provider's documented process."},
        "estimates": {},
        "prerequisites": [],
        "oauth_configuration": {},
        "setup_steps": [],
        "approval": {},
        "blockers": [],
        "agent_vs_human": {},
        "limitations": [],
    }


class GuideCompositionTests(unittest.IsolatedAsyncioTestCase):
    def test_composer_context_is_built_from_reconciled_snapshot(self):
        context = build_composer_context(_snapshot())
                assert context["application"]["canonical_name"] == "Example App"
    assert context["managed_auth"]["availability"] == "available"
    assert context["claims"][0]["claim_text"] == "Redirect URIs must match exactly."


    async def test_compose_guide_injects_backend_owned_fields_and_validates(self):
        calls = []
                async def composer(context, schema):
                calls.append((context, schema))
                return _draft()

            output = await compose_guide(_snapshot(), composer, generated_at=datetime(2026, 12, 7, tzinfo=timezone.utc))
        assert len(calls) == 1
        assert output["contract_version"] == "guide_composition.output.v1"
            guide = output["guide_json"]
        assert set(guide) == set(GuideComposerDraft.model_fields) | set(BACKEND_OWNED_FIELDS)
        assert guide["application"]["name"] == "Example App"
    assert guide["managed_auth"]["availability"] == "available"
    assert guide["testing"]["checks_not_performed"][0]["reason"].startswith("This test was planned")
    assert guide["testing"]["checks_performed"] == []


    async def test_composer_cannot_supply_backend_owned_sections(self):
    async def composer(context, schema):
            return {**_draft(), "application":{"name":"forged"}}
            with self.assertRaises(GuideCompositionError):
            await compose_guide(_snapshot(), composer)


    async def test_invalid_snapshot_fails_before_composer_is_called(self):
            snapshot = _snapshot().model_copy(update={"claims":[]})
            called = False
    async def composer(context, schema):
            nonlocal called
            called = True
        return _draft()
    with self.assertRaises(GuideCompositionError):
            await compose_guide(snapshot, composer)
            assert not called
