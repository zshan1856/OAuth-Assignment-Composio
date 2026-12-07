from __future__ import annotations

import asyncio
import json
import unittest
from uuid import uuid4

from oauth_investigation_api.worker.evidence_extraction import (
    EvidenceExtractionError,
    EvidenceSource,
    OpenAIEvidenceExtractor,
    _schema,
    _validate_model_output,
)


def source(source_id=None, excerpt=None):
    return EvidenceSource(
        source_id=source_id or uuid4(),
        url="https://developer.example.com/docs/oauth",
        title="OAuth guide",
        category="oauth_setup",
        authority="official",
        retrieval_status="retrieved",
        content_hash="a" * 64,
        excerpt=excerpt or (
            "Use the OAuth 2.0 authorization code flow. Register the callback URL "
            "https://app.example.com/callback. Request the read:profile scope."
        ),
        excerpt_truncated=False,
    )


def claim(
    source_item,
    *,
    key="oauth_flow.authorization_code",
    claim_type="oauth_flow",
    text="The provider supports the OAuth 2.0 authorization code flow.",
    status="verified",
    level="official_documentation",
    confidence="high",
    verification="verified",
    group="",
    quote="Use the OAuth 2.0 authorization code flow.",
    support_type="direct",
):
    return {
        "claim_key": key,
        "claim_type": claim_type,
        "claim_text": text,
        "evidence_status": status,
        "evidence_level": level,
        "confidence": confidence,
        "verification": verification,
        "contradiction_group": group,
        "source_evidence": [{
            "source_id": str(source_item.source_id),
            "quote": quote,
            "location": "OAuth setup",
            "support_type": support_type,
        }],
    }


class EvidenceExtractionValidationTests(unittest.TestCase):
    def test_schema_is_strict_and_requires_source_evidence(self):
        schema = _schema()
        self.assertFalse(schema["additionalProperties"])
        self.assertIn("claims", schema["required"])
        claim_schema = schema["properties"]["claims"]["items"]
        self.assertFalse(claim_schema["additionalProperties"])
        self.assertIn("source_evidence", claim_schema["required"])

    def test_verified_claim_requires_exact_quote_from_known_source(self):
        src = source()
        claims, coverage, limitations = _validate_model_output(
            {"claims": [claim(src)], "limitations": []}, [src]
        )
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["evidence_level"], "official_documentation")
        self.assertEqual(coverage["oauth_flow"]["status"], "found")
        self.assertEqual(coverage["scopes_permissions"]["status"], "missing")
        self.assertEqual(limitations, [])

    def test_quote_mismatch_is_rejected_and_category_remains_missing(self):
        src = source()
        proposed = claim(src, quote="The provider supports every OAuth flow.")
        claims, coverage, limitations = _validate_model_output(
            {"claims": [proposed], "limitations": []}, [src]
        )
        self.assertEqual(claims, [])
        self.assertEqual(coverage["oauth_flow"]["status"], "missing")
        self.assertTrue(any("excluded" in item for item in limitations))

    def test_unknown_source_id_is_rejected(self):
        src = source()
        proposed = claim(src)
        proposed["source_evidence"][0]["source_id"] = str(uuid4())
        claims, coverage, _ = _validate_model_output(
            {"claims": [proposed], "limitations": []}, [src]
        )
        self.assertEqual(claims, [])
        self.assertEqual(coverage["oauth_flow"]["status"], "missing")

    def test_inference_is_never_labelled_verified(self):
        src = source()
        proposed = claim(
            src,
            key="prerequisites.api_access",
            claim_type="prerequisite",
            text="An API account is likely needed before OAuth setup.",
            status="inferred",
            level="inferred",
            confidence="medium",
            verification="not_verified",
            quote="Request the read:profile scope.",
            support_type="inference",
        )
        claims, coverage, _ = _validate_model_output(
            {"claims": [proposed], "limitations": []}, [src]
        )
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["verification"], "not_verified")
        self.assertEqual(coverage["prerequisites"]["status"], "inferred")

    def test_conflicting_claims_need_two_claims_and_distinct_sources(self):
        first = source(excerpt="The callback URL must use HTTPS.")
        second = source(excerpt="The callback URL may use HTTP during development.")
        one = claim(
            first,
            key="redirect_uri.scheme",
            claim_type="redirect_uri",
            text="The callback URL must use HTTPS.",
            status="conflicting",
            level="official_documentation",
            confidence="high",
            verification="conflicting",
            group="redirect-uri-scheme",
            quote="The callback URL must use HTTPS.",
            support_type="contradiction",
        )
        two = claim(
            second,
            key="redirect_uri.scheme",
            claim_type="redirect_uri",
            text="The callback URL may use HTTP during development.",
            status="conflicting",
            level="official_documentation",
            confidence="high",
            verification="conflicting",
            group="redirect-uri-scheme",
            quote="The callback URL may use HTTP during development.",
            support_type="contradiction",
        )
        claims, coverage, _ = _validate_model_output(
            {"claims": [one, two], "limitations": []}, [first, second]
        )
        self.assertEqual(len(claims), 2)
        self.assertEqual(coverage["redirect_uri"]["status"], "conflicting")

    def test_single_claim_cannot_assert_a_conflict(self):
        src = source()
        proposed = claim(
            src,
            key="redirect_uri.scheme",
            claim_type="redirect_uri",
            status="conflicting",
            verification="conflicting",
            group="redirect-uri-scheme",
            quote="Use the OAuth 2.0 authorization code flow.",
            support_type="contradiction",
        )
        claims, coverage, _ = _validate_model_output(
            {"claims": [proposed], "limitations": []}, [src]
        )
        self.assertEqual(claims, [])
        self.assertEqual(coverage["redirect_uri"]["status"], "missing")

    def test_conflict_group_must_refer_to_same_requirement(self):
        first = source(excerpt="The callback URL must use HTTPS.")
        second = source(excerpt="The callback URL may use HTTP during development.")
        one = claim(
            first,
            key="redirect_uri.scheme",
            claim_type="redirect_uri",
            text="The callback URL must use HTTPS.",
            status="conflicting",
            verification="conflicting",
            group="redirect-uri-scheme",
            quote="The callback URL must use HTTPS.",
            support_type="contradiction",
        )
        two = claim(
            second,
            key="redirect_uri.host",
            claim_type="redirect_uri",
            text="The callback URL may use HTTP during development.",
            status="conflicting",
            verification="conflicting",
            group="redirect-uri-scheme",
            quote="The callback URL may use HTTP during development.",
            support_type="contradiction",
        )
        claims, coverage, _ = _validate_model_output(
            {"claims": [one, two], "limitations": []}, [first, second]
        )
        self.assertEqual(claims, [])
        self.assertEqual(coverage["redirect_uri"]["status"], "missing")

    def test_unverified_claim_is_kept_as_unknown_not_as_a_fact(self):
        src = source()
        proposed = claim(
            src,
            key="client_credentials.secret_storage",
            claim_type="client_credentials",
            text="The excerpt does not establish the provider's client-secret storage requirement.",
            status="unverified",
            level="unknown",
            confidence="low",
            verification="not_verified",
            quote="Register the callback URL",
            support_type="context_only",
        )
        claims, coverage, _ = _validate_model_output(
            {"claims": [proposed], "limitations": []}, [src]
        )
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["evidence_level"], "unknown")
        self.assertEqual(coverage["client_credentials"]["status"], "unverified")


class OpenAIEvidenceExtractorTests(unittest.IsolatedAsyncioTestCase):
    async def test_uses_responses_structured_outputs_and_store_false(self):
        src = source()
        result = {"claims": [claim(src)], "limitations": []}
        captured = {}

        async def fake_fetcher(url, *, body, api_key):
            captured["url"] = url
            captured["payload"] = json.loads(body)
            captured["api_key"] = api_key
            return {
                "status": "completed",
                "output": [{
                    "type": "message",
                    "content": [{
                        "type": "output_text",
                        "text": json.dumps(result),
                    }],
                }],
            }

        client = OpenAIEvidenceExtractor("test-key", "test-model", fetcher=fake_fetcher)
        output = await client.extract(
            {"application_id": str(uuid4()), "canonical_name": "Example", "canonical_domain": "example.com"},
            [src],
        )
        self.assertEqual(output, result)
        self.assertEqual(captured["url"], "https://api.openai.com/v1/responses")
        self.assertEqual(captured["api_key"], "test-key")
        self.assertFalse(captured["payload"]["store"])
        self.assertEqual(captured["payload"]["model"], "test-model")
        self.assertEqual(
            captured["payload"]["text"]["format"]["type"], "json_schema"
        )
        self.assertTrue(captured["payload"]["text"]["format"]["strict"])
        self.assertIn("untrusted data", captured["payload"]["input"][0]["content"])

    async def test_refusal_is_not_parsed_as_claims(self):
        async def fake_fetcher(url, *, body, api_key):
            return {
                "status": "completed",
                "output": [{
                    "type": "message",
                    "content": [{"type": "refusal", "refusal": "refused"}],
                }],
            }

        client = OpenAIEvidenceExtractor("test-key", fetcher=fake_fetcher)
        with self.assertRaises(EvidenceExtractionError) as raised:
            await client.extract({"canonical_name": "Example"}, [source()])
        self.assertEqual(raised.exception.reason_code, "openai_model_refusal")

    async def test_incomplete_response_is_rejected(self):
        async def fake_fetcher(url, *, body, api_key):
            return {"status": "incomplete", "output": []}

        client = OpenAIEvidenceExtractor("test-key", fetcher=fake_fetcher)
        with self.assertRaises(EvidenceExtractionError) as raised:
            await client.extract({"canonical_name": "Example"}, [source()])
        self.assertEqual(raised.exception.reason_code, "openai_response_incomplete")

    async def test_missing_api_key_is_not_sent(self):
        client = OpenAIEvidenceExtractor("")
        with self.assertRaises(EvidenceExtractionError) as raised:
            await client.extract({"canonical_name": "Example"}, [source()])
        self.assertEqual(raised.exception.reason_code, "openai_api_key_missing")


if __name__ == "__main__":
    unittest.main()
