from __future__ import annotations

import asyncio
import json
import unittest

from oauth_investigation_api.worker.openai_specialized_agent import (
    OpenAISpecializedAgentClient,
    _agent_schema,
)


class OpenAISpecializedAgentTests(unittest.TestCase):
    def test_agent_schemas_are_strict_and_agent_specific(self):
        resolver = _agent_schema("application_resolver")
        discovery = _agent_schema("documentation_discovery")
        planner = _agent_schema("test_planner")
        self.assertNotEqual(
            resolver["properties"]["result"],
            discovery["properties"]["result"],
        )
        self.assertNotEqual(
            discovery["properties"]["result"],
            planner["properties"]["result"],
        )

        def assert_strict(node):
            if isinstance(node, dict):
                if node.get("type") == "object":
                    self.assertIs(node.get("additionalProperties"), False)
                    self.assertEqual(
                        set(node.get("required", [])),
                        set(node.get("properties", {}).keys()),
                    )
                for value in node.values():
                    assert_strict(value)
            elif isinstance(node, list):
                for value in node:
                    assert_strict(value)

        for schema in (resolver, discovery, planner):
            assert_strict(schema)

    def test_client_sends_bounded_structured_request_and_parses_envelope(self):
        captured = {}

        async def request(url, headers, payload, timeout_seconds, max_response_bytes):
            captured.update({
                "url": url,
                "headers": headers,
                "payload": payload,
                "timeout": timeout_seconds,
                "max_response_bytes": max_response_bytes,
            })
            response = {
                "status": "completed",
                "output": [{
                    "type": "message",
                    "content": [{
                        "type": "output_text",
                        "text": json.dumps({
                            "contract_version": "agent.output.v1",
                            "agent_name": "application_resolver",
                            "status": "completed",
                            "result": {
                                "selected_candidate_id": None,
                                "candidate_rationales": [],
                                "ambiguity": "unknown",
                                "scenario_interpretation": None,
                            },
                            "limitations": [],
                            "review_questions": [],
                        }),
                    }],
                }],
            }
            return 200, response

        client = OpenAISpecializedAgentClient(
            api_key="test-key",
            model="test-model",
            request=request,
        )
        result = asyncio.run(client(
            "application_resolver",
            {"submitted_input": "Example App", "candidates": []},
        ))
        self.assertEqual(result["agent_name"], "application_resolver")
        self.assertEqual(captured["payload"]["store"], False)
        self.assertEqual(captured["payload"]["max_output_tokens"], 10000)
        self.assertEqual(
            captured["payload"]["text"]["format"]["schema"],
            _agent_schema("application_resolver"),
        )
        self.assertEqual(captured["headers"]["Authorization"], "Bearer test-key")

    def test_client_returns_refusal_as_empty_refused_envelope(self):
        async def request(*_args):
            return 200, {
                "status": "completed",
                "output": [{
                    "type": "message",
                    "content": [{"type": "refusal", "refusal": "not supported"}],
                }],
            }

        client = OpenAISpecializedAgentClient(
            api_key="test-key",
            model="test-model",
            request=request,
        )
        result = asyncio.run(client("test_planner", {"claims": []}))
        self.assertEqual(result["status"], "refused")
        self.assertEqual(result["result"], {})


if __name__ == "__main__":
    unittest.main()
