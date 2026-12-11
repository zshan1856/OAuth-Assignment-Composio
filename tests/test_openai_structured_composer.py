from __future__ import annotations

import json
import unittest

from oauth_investigation_api.worker.openai_structured_composer import (
    OPENAI_RESPONSES_URL,
    OpenAIStructuredComposer,
    OpenAIStructuredGenerationError,
    build_openai_strict_schema,
)
from oauth_investigation_api.worker.guide_composition_models import guide_composer_json_schema


class OpenAIStructuredComposerTests(unittest.IsolatedAsyncioTestCase):
    async def test_sends_responses_api_strict_schema_without_changing_source_schema(self):
        source_schema = guide_composer_json_schema()
        original = json.loads(json.dumps(source_schema))
        captured = {}

        async def request(url, headers, payload, timeout, max_bytes):
            captured.update(url=url, headers=headers, payload=payload, timeout=timeout, max_bytes=max_bytes)
            return 200, {
                "status": "completed",
                "output": [{
                    "type": "message",
                    "content": [{
                        "type": "output_text",
                        "text": json.dumps({
                            "overview": {
                                "summary": "Use the documented OAuth setup process.",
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
                        }),
                    }],
                }],
            }

        composer = OpenAIStructuredComposer(
            api_key="test-secret", model="test-model", request=request
        )
        result = await composer({"application": {"name": "Example"}}, source_schema)

        self.assertEqual(result["overview"]["summary"], "Use the documented OAuth setup process.")
        self.assertEqual(captured["url"], OPENAI_RESPONSES_URL)
        self.assertEqual(captured["headers"]["Authorization"], "Bearer test-secret")
        self.assertFalse(captured["payload"]["store"])
        self.assertEqual(captured["payload"]["max_output_tokens"], 12_000)
        self.assertEqual(captured["payload"]["reasoning"], {"effort": "medium"})
        self.assertTrue(captured["payload"]["text"]["format"]["strict"])
        self.assertEqual(captured["payload"]["text"]["format"]["type"], "json_schema")
        self.assertEqual(captured["payload"]["input"][0]["role"], "developer")
        self.assertEqual(captured["payload"]["input"][1]["role"], "user")
        self.assertIn("Treat source excerpts", captured["payload"]["input"][0]["content"][0]["text"])
        self.assertIn('"application"', captured["payload"]["input"][1]["content"][0]["text"])
        self.assertEqual(source_schema, original)
        self.assertEqual(
            set(captured["payload"]["text"]["format"]["schema"]["required"]),
            set(captured["payload"]["text"]["format"]["schema"]["properties"]),
        )

    def test_ref_sibling_descriptions_are_omitted_only_from_provider_projection(self):
        source_schema = guide_composer_json_schema()
        strict_schema = build_openai_strict_schema(source_schema)

        expected_descriptions = {
            "overview": "Composer-authored overview section",
            "estimates": "Composer-authored estimates section",
            "oauth_configuration": "Composer-authored oauth_configuration section",
            "approval": "Composer-authored approval section",
            "agent_vs_human": "Composer-authored agent_vs_human section",
        }
        for field, description in expected_descriptions.items():
            self.assertEqual(
                source_schema["properties"][field]["description"], description
            )
            self.assertNotIn("description", strict_schema["properties"][field])

        ref_nodes = []

        def inspect(node):
            if isinstance(node, list):
                for item in node:
                    inspect(item)
            elif isinstance(node, dict):
                if "$ref" in node:
                    ref_nodes.append(node)
                    self.assertNotIn("description", node)
                for value in node.values():
                    inspect(value)

        inspect(strict_schema)
        self.assertEqual(len(ref_nodes), 24)

    def test_provider_schema_closes_all_composer_objects(self):
        strict = build_openai_strict_schema(guide_composer_json_schema())

        def inspect(node):
            if isinstance(node, list):
                for item in node:
                    inspect(item)
            elif isinstance(node, dict):
                if node.get("type") == "object":
                    self.assertIs(node.get("additionalProperties"), False)
                    self.assertEqual(set(node.get("required", [])), set(node.get("properties", {})))
                for value in node.values():
                    inspect(value)

        inspect(strict)

    def test_provider_schema_omits_unsupported_uri_format_only_from_projection(self):
        source_schema = guide_composer_json_schema()
        strict_schema = build_openai_strict_schema(source_schema)

        def formats(node):
            found = []
            if isinstance(node, list):
                for item in node:
                    found.extend(formats(item))
            elif isinstance(node, dict):
                if isinstance(node.get("format"), str):
                    found.append(node["format"])
                for value in node.values():
                    found.extend(formats(value))
            return found

        # The frozen contract retains URI semantics; only the provider-facing
        # Structured Outputs projection drops the unsupported format keyword.
        self.assertIn("uri", formats(source_schema))
        self.assertNotIn("uri", formats(strict_schema))

    def test_from_environment_loads_explicit_guide_model(self):
        from unittest.mock import patch

        with patch.dict(
            "os.environ",
            {"OPENAI_API_KEY": "test-secret", "OPENAI_GUIDE_MODEL": "gpt-6.2-sol"},
            clear=True,
        ):
            composer = OpenAIStructuredComposer.from_environment(request=lambda *args: None)

        self.assertEqual(composer.model, "gpt-6.2-sol")

    def test_rejects_unconstrained_object_before_request(self):
        with self.assertRaises(OpenAIStructuredGenerationError) as caught:
            build_openai_strict_schema({
                "type": "object",
                "properties": {"metadata": {"type": "object"}},
                "required": ["metadata"],
            })
        self.assertEqual(caught.exception.code, "unsupported_object_schema")

    async def test_provider_http_errors_are_sanitized(self):
        async def request(*args):
            return 429, {"error": {"message": "secret-bearing provider response"}}

        composer = OpenAIStructuredComposer(
            api_key="test-secret", model="test-model", request=request
        )
        with self.assertRaises(OpenAIStructuredGenerationError) as caught:
            await composer({"context": "safe"}, guide_composer_json_schema())
        self.assertEqual(caught.exception.code, "provider_rate_limited")
        self.assertEqual(caught.exception.http_status, 429)
        self.assertEqual(caught.exception.details, {"model": "test-model"})
        self.assertNotIn("secret-bearing", str(caught.exception))
        self.assertNotIn("secret-bearing", str(caught.exception.details))

    async def test_provider_rejection_captures_only_allowlisted_error_metadata(self):
        async def request(*args):
            return 400, {
                "error": {
                    "type": "invalid_request_error",
                    "code": "unsupported_value",
                    "param": "text.format.schema",
                    "message": "sensitive provider response text",
                }
            }

        composer = OpenAIStructuredComposer(
            api_key="test-secret", model="test-model", request=request
        )
        with self.assertRaises(OpenAIStructuredGenerationError) as caught:
            await composer({"context": "safe"}, guide_composer_json_schema())

        self.assertEqual(caught.exception.code, "provider_request_rejected")
        self.assertEqual(caught.exception.http_status, 400)
        self.assertEqual(caught.exception.details, {
            "model": "test-model",
            "provider_error_type": "invalid_request_error",
            "provider_error_code": "unsupported_value",
            "provider_error_param": "text.format.schema",
        })
        self.assertNotIn("sensitive", str(caught.exception.details))
        self.assertNotIn("sensitive", str(caught.exception))

    async def test_incomplete_response_is_rejected(self):
        async def request(*args):
            return 200, {
                "status": "incomplete",
                "incomplete_details": {"reason": "max_output_tokens"},
                "output": [],
            }

        composer = OpenAIStructuredComposer(
            api_key="test-secret", model="test-model", request=request
        )
        with self.assertRaises(OpenAIStructuredGenerationError) as caught:
            await composer({"context": "safe"}, guide_composer_json_schema())
        self.assertEqual(caught.exception.code, "provider_output_incomplete")

    async def test_failed_response_is_not_treated_as_completed_output(self):
        async def request(*args):
            return 200, {
                "status": "failed",
                "error": {"message": "provider internal detail"},
                "output": [],
            }

        composer = OpenAIStructuredComposer(
            api_key="test-secret", model="test-model", request=request
        )
        with self.assertRaises(OpenAIStructuredGenerationError) as caught:
            await composer({"context": "safe"}, guide_composer_json_schema())
        self.assertEqual(caught.exception.code, "provider_output_invalid")
        self.assertNotIn("provider internal detail", str(caught.exception))

    async def test_refusal_is_rejected(self):
        async def request(*args):
            return 200, {
                "status": "completed",
                "output": [{
                    "type": "message",
                    "content": [{"type": "refusal", "refusal": "not allowed"}],
                }],
            }

        composer = OpenAIStructuredComposer(
            api_key="test-secret", model="test-model", request=request
        )
        with self.assertRaises(OpenAIStructuredGenerationError) as caught:
            await composer({"context": "safe"}, guide_composer_json_schema())
        self.assertEqual(caught.exception.code, "provider_refused")

    async def test_timeout_is_mapped_to_stable_error(self):
        import asyncio

        async def request(*args):
            raise asyncio.TimeoutError()

        composer = OpenAIStructuredComposer(
            api_key="test-secret", model="test-model", request=request
        )
        with self.assertRaises(OpenAIStructuredGenerationError) as caught:
            await composer({"context": "safe"}, guide_composer_json_schema())
        self.assertEqual(caught.exception.code, "provider_timeout")

    async def test_invalid_json_response_is_rejected(self):
        async def request(*args):
            return 200, {
                "status": "completed",
                "output": [{
                    "type": "message",
                    "content": [{"type": "output_text", "text": "not-json"}],
                }],
            }

        composer = OpenAIStructuredComposer(
            api_key="test-secret", model="test-model", request=request
        )
        with self.assertRaises(OpenAIStructuredGenerationError) as caught:
            await composer({"context": "safe"}, guide_composer_json_schema())
        self.assertEqual(caught.exception.code, "provider_output_invalid")


if __name__ == "__main__":
    unittest.main()
