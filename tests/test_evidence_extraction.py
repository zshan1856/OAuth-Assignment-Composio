from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

from oauth_investigation_api.worker.evidence_extraction import (
    EvidenceExtractionError,
    EvidenceSource,
    MAX_RESPONSE_BYTES,
    OpenAIEvidenceExtractor,
    _read_openai_http_response,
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
    text="Use the OAuth 2.0 authorization code flow.",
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


class _FakeContent:
    def __init__(self, chunks):
        self.chunks = chunks

    async def iter_chunked(self, _size):
        for chunk in self.chunks:
            yield chunk


class _FakeResponse:
    def __init__(self, status=200, headers=None, chunks=None):
        self.status = status
        self.headers = headers or {"content-type": "application/json"}
        self.content = _FakeContent(chunks or [b'{"ok":true}'])


class _RaisesOnEnter:
    def __init__(self, error):
        self.error = error

    async def __aenter__(self):
        raise self.error

    async def __aexit__(self, *_args):
        return False


class _FakeSession:
    def __init__(self, error):
        self.error = error

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    def post(self, *_args, **_kwargs):
        return _RaisesOnEnter(self.error)


class EvidenceExtractionValidationTests(unittest.TestCase):
    def test_schema_is_strict_and_requires_source_evidence(self):
        schema = _schema()
        self.assertFalse(schema["additionalProperties"])
        self.assertIn("claims", schema["required"])
        claim_schema = schema["properties"]["claims"]["items"]
        self.assertFalse(claim_schema["additionalProperties"])
        self.assertIn("source_evidence", claim_schema["required"])

    def test_claim_list_over_the_limit_is_truncated_not_rejected(self):
        from oauth_investigation_api.worker.evidence_extraction import MAX_CLAIMS
        src = source()
        items = [claim(src, key=f"oauth_flow.item_{index}") for index in range(MAX_CLAIMS + 3)]
        claims, _coverage, limitations = _validate_model_output(
            {"claims": items, "limitations": []}, [src]
        )
        self.assertLessEqual(len(claims), MAX_CLAIMS)
        self.assertTrue(any("3 additional model-proposed" in item for item in limitations))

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

    def test_claim_enrichment_is_kept_and_bounded(self):
        src = source()
        item = claim(src)
        item["plain_summary"] = "  Use   the authorization code flow for user sign-in. "
        item["claim_value"] = "authorization_code"
        item["applies_to"] = "OAuth apps"
        claims, _, _ = _validate_model_output({"claims": [item], "limitations": []}, [src])
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["plain_summary"], "Use the authorization code flow for user sign-in.")
        self.assertEqual(claims[0]["claim_value"], "authorization_code")
        self.assertEqual(claims[0]["applies_to"], "OAuth apps")

    def test_empty_enrichment_fields_are_omitted(self):
        src = source()
        item = claim(src)
        item.update({"plain_summary": "", "claim_value": "", "applies_to": ""})
        claims, _, _ = _validate_model_output({"claims": [item], "limitations": []}, [src])
        self.assertNotIn("claim_value", claims[0])

    def test_unknown_extra_claim_field_is_still_rejected(self):
        src = source()
        item = claim(src)
        item["invented"] = "x"
        claims, _, _ = _validate_model_output({"claims": [item], "limitations": []}, [src])
        self.assertEqual(claims, [])

    def test_paraphrased_verified_claim_is_stored_as_its_verbatim_quote(self):
        src = source()
        unrelated = claim(
            src,
            text="The provider requires refresh tokens.",
            quote="Use the OAuth 2.0 authorization code flow.",
        )
        claims, coverage, limitations = _validate_model_output(
            {"claims": [unrelated], "limitations": []}, [src]
        )
        # The paraphrase is never stored: the verbatim quote becomes the claim.
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["claim_text"], "Use the OAuth 2.0 authorization code flow.")
        self.assertNotIn("refresh tokens", claims[0]["claim_text"])

    def test_verified_claim_must_equal_its_direct_quotation(self):
        src = source()
        proposed = claim(
            src,
            text="Register the callback URL https://app.example.com/callback.",
            quote="Register the callback URL https://app.example.com/callback.",
        )
        claims, _, _ = _validate_model_output(
            {"claims": [proposed], "limitations": []}, [src]
        )
        self.assertEqual(len(claims), 1)

    def test_verified_claim_text_never_omits_context_from_its_quote(self):
        src = source(excerpt="Do not use the OAuth 2.0 authorization code flow.")
        proposed = claim(
            src,
            text="Use the OAuth 2.0 authorization code flow.",
            quote="Do not use the OAuth 2.0 authorization code flow.",
        )
        claims, coverage, _ = _validate_model_output(
            {"claims": [proposed], "limitations": []}, [src]
        )
        # The context-dropping paraphrase is replaced by the full quotation.
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["claim_text"], "Do not use the OAuth 2.0 authorization code flow.")

    def test_rejection_diagnostics_identify_the_reason_and_proposed_index(self):
        src = source()
        invalid_source = claim(src)
        invalid_source["source_evidence"][0]["source_id"] = str(uuid4())
        non_atomic = claim(
            src,
            text="Use the OAuth 2.0 authorization code flow. Register the callback URL https://app.example.com/callback.",
            quote="Use the OAuth 2.0 authorization code flow. Register the callback URL https://app.example.com/callback.",
        )
        diagnostics = []
        claims, _, _ = _validate_model_output(
            {"claims": [invalid_source, non_atomic], "limitations": []},
            [src],
            diagnostics,
        )
        self.assertEqual(claims, [])
        self.assertEqual(
            [(item["proposed_claim_index"], item["category"]) for item in diagnostics],
            [(0, "source_reference_invalid"), (1, "claim_not_atomic")],
        )

    def test_common_abbreviations_do_not_split_an_atomic_claim(self):
        quote = "Use e.g. the OAuth 2.0 authorization code flow."
        src = source(excerpt=quote)
        proposed = claim(src, text=quote, quote=quote)
        claims, coverage, _ = _validate_model_output(
            {"claims": [proposed], "limitations": []}, [src]
        )
        self.assertEqual(len(claims), 1)
        self.assertEqual(coverage["oauth_flow"]["status"], "found")

    def test_version_numbers_and_urls_do_not_split_an_atomic_claim(self):
        quote = "Use OAuth 2.0 at https://example.com/oauth for authorization."
        src = source(excerpt=quote)
        proposed = claim(src, text=quote, quote=quote)
        claims, coverage, _ = _validate_model_output(
            {"claims": [proposed], "limitations": []}, [src]
        )
        self.assertEqual(len(claims), 1)
        self.assertEqual(coverage["oauth_flow"]["status"], "found")

    def test_independent_sentences_are_still_rejected(self):
        quote = (
            "Use the OAuth 2.0 authorization code flow. "
            "Register the callback URL https://app.example.com/callback."
        )
        src = source(excerpt=quote)
        proposed = claim(src, text=quote, quote=quote)
        diagnostics = []
        claims, _, _ = _validate_model_output(
            {"claims": [proposed], "limitations": []}, [src], diagnostics
        )
        self.assertEqual(claims, [])
        self.assertEqual(diagnostics[0]["category"], "claim_not_atomic")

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


class _FakeResolver:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


class _FakeConnector:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


class OpenAITransportValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_redirects_without_following_them(self):
        with self.assertRaises(EvidenceExtractionError) as raised:
            await _read_openai_http_response(_FakeResponse(status=302))
        self.assertEqual(raised.exception.reason_code, "openai_request_rejected")

    async def test_rejects_non_json_content_type(self):
        response = _FakeResponse(headers={"content-type": "text/html"})
        with self.assertRaises(EvidenceExtractionError) as raised:
            await _read_openai_http_response(response)
        self.assertEqual(raised.exception.reason_code, "openai_response_content_type_invalid")

    async def test_rejects_declared_oversized_response(self):
        response = _FakeResponse(headers={
            "content-type": "application/json",
            "Content-Length": str(MAX_RESPONSE_BYTES + 1),
        })
        with self.assertRaises(EvidenceExtractionError) as raised:
            await _read_openai_http_response(response)
        self.assertEqual(raised.exception.reason_code, "openai_response_too_large")

    async def test_rejects_streamed_oversized_response(self):
        response = _FakeResponse(chunks=[b"x" * (MAX_RESPONSE_BYTES + 1)])
        with self.assertRaises(EvidenceExtractionError) as raised:
            await _read_openai_http_response(response)
        self.assertEqual(raised.exception.reason_code, "openai_response_too_large")

    async def test_maps_authentication_and_rate_limit_responses(self):
        for status, expected in (
            (401, "openai_authentication_failed"),
            (403, "openai_authentication_failed"),
            (429, "openai_rate_limited"),
        ):
            with self.subTest(status=status):
                with self.assertRaises(EvidenceExtractionError) as raised:
                    await _read_openai_http_response(_FakeResponse(status=status))
                self.assertEqual(raised.exception.reason_code, expected)

    async def test_resolver_and_connector_are_closed_after_transport_failure(self):
        from oauth_investigation_api.worker import evidence_extraction as module
        from oauth_investigation_api.worker.safe_http import WorkerFetchError

        resolver = _FakeResolver()
        connector = _FakeConnector()
        with (
            patch.object(module, "PinnedPublicResolver", return_value=resolver),
            patch.object(module.aiohttp, "TCPConnector", return_value=connector),
            patch.object(module.aiohttp, "ClientSession", return_value=_FakeSession(
                WorkerFetchError("dns_resolution_failed")
            )),
        ):
            client = OpenAIEvidenceExtractor("test-key")
            with self.assertRaises(EvidenceExtractionError):
                await client._fetch(b"{}")
        self.assertTrue(connector.closed)
        self.assertTrue(resolver.closed)

    async def test_dns_failure_is_converted_to_controlled_network_error(self):
        from oauth_investigation_api.worker import evidence_extraction as module
        from oauth_investigation_api.worker.safe_http import WorkerFetchError

        fake_connector = type("FakeConnector", (), {"closed": True})()
        with (
            patch.object(module, "PinnedPublicResolver", return_value=_FakeResolver()),
            patch.object(module.aiohttp, "TCPConnector", return_value=fake_connector),
            patch.object(module.aiohttp, "ClientSession", return_value=_FakeSession(
                WorkerFetchError("dns_resolution_failed")
            )),
        ):
            client = OpenAIEvidenceExtractor("test-key")
            with self.assertRaises(EvidenceExtractionError) as raised:
                await client._fetch(b"{}")
        self.assertEqual(raised.exception.reason_code, "openai_network_unavailable")

    async def test_private_address_rejection_is_not_hidden_as_generic_failure(self):
        from oauth_investigation_api.worker import evidence_extraction as module
        from oauth_investigation_api.worker.safe_http import WorkerFetchError

        fake_connector = type("FakeConnector", (), {"closed": True})()
        with (
            patch.object(module, "PinnedPublicResolver", return_value=_FakeResolver()),
            patch.object(module.aiohttp, "TCPConnector", return_value=fake_connector),
            patch.object(module.aiohttp, "ClientSession", return_value=_FakeSession(
                WorkerFetchError("non_public_address")
            )),
        ):
            client = OpenAIEvidenceExtractor("test-key")
            with self.assertRaises(EvidenceExtractionError) as raised:
                await client._fetch(b"{}")
        self.assertEqual(raised.exception.reason_code, "openai_destination_rejected")

    async def test_network_timeout_is_converted_to_controlled_error(self):
        from oauth_investigation_api.worker import evidence_extraction as module

        fake_connector = type("FakeConnector", (), {"closed": True})()
        with (
            patch.object(module, "PinnedPublicResolver", return_value=_FakeResolver()),
            patch.object(module.aiohttp, "TCPConnector", return_value=fake_connector),
            patch.object(module.aiohttp, "ClientSession", return_value=_FakeSession(
                asyncio.TimeoutError()
            )),
        ):
            client = OpenAIEvidenceExtractor("test-key")
            with self.assertRaises(EvidenceExtractionError) as raised:
                await client._fetch(b"{}")
        self.assertEqual(raised.exception.reason_code, "openai_network_unavailable")


if __name__ == "__main__":
    unittest.main()
