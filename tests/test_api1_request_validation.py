"""API 1.1 request validation tests; no database or network access is used."""

import json
import unittest

from fastapi.testclient import TestClient
from pydantic import ValidationError

from oauth_investigation_api.api1_body_limit import API1_BODY_LIMIT_BYTES
from oauth_investigation_api.api1_models import InvestigationCreateRequest
from oauth_investigation_api.app import create_app


class Api1RequestModelTests(unittest.TestCase):
    def test_accepts_required_input_and_preserves_exact_submitted_value(self):
        submitted = "  Example Application  "
        parsed = InvestigationCreateRequest.model_validate(
            {"application_input": submitted}
        )
        self.assertEqual(parsed.application_input, submitted)
        self.assertIsNone(parsed.scenario_description)

    def test_accepts_optional_scenario_at_exact_character_limit(self):
        scenario = "s" * 4_000
        parsed = InvestigationCreateRequest.model_validate(
            {"application_input": "Example", "scenario_description": scenario}
        )
        self.assertEqual(parsed.scenario_description, scenario)

    def test_rejects_blank_application_input(self):
        for value in ("", " ", "\t\n  "):
            with self.subTest(value=repr(value)):
                with self.assertRaises(ValidationError):
                    InvestigationCreateRequest.model_validate(
                        {"application_input": value}
                    )

    def test_rejects_application_input_over_2048_characters(self):
        with self.assertRaises(ValidationError):
            InvestigationCreateRequest.model_validate(
                {"application_input": "a" * 2_049}
            )

    def test_rejects_scenario_over_4000_characters(self):
        with self.assertRaises(ValidationError):
            InvestigationCreateRequest.model_validate(
                {
                    "application_input": "Example",
                    "scenario_description": "s" * 4_001,
                }
            )

    def test_rejects_unknown_fields(self):
        with self.assertRaises(ValidationError):
            InvestigationCreateRequest.model_validate(
                {"application_input": "Example", "unexpected": "value"}
            )

    def test_rejects_non_string_values_without_coercion(self):
        with self.assertRaises(ValidationError):
            InvestigationCreateRequest.model_validate(
                {"application_input": 123}
            )

    def test_rejects_non_object_request(self):
        with self.assertRaises(ValidationError):
            InvestigationCreateRequest.model_validate(["Example"])


class Api1BodyLimitTests(unittest.TestCase):
    def test_body_at_exact_8_kib_limit_reaches_routing(self):
        body = b" " * API1_BODY_LIMIT_BYTES
        with TestClient(create_app()) as client:
            response = client.post(
                "/api/v1/investigations",
                content=body,
                headers={"Content-Type": "application/json"},
            )
        # API 1 is intentionally not registered in this increment. A 404 proves
        # the exact-limit body passed the size guard and reached route dispatch.
        self.assertEqual(response.status_code, 404)

    def test_body_one_byte_over_8_kib_is_rejected_before_route_dispatch(self):
        body = b" " * (API1_BODY_LIMIT_BYTES + 1)
        with TestClient(create_app()) as client:
            response = client.post(
                "/api/v1/investigations",
                content=body,
                headers={"Content-Type": "application/json"},
            )

        self.assertEqual(response.status_code, 422)
        payload = response.json()["error"]
        self.assertEqual(
            set(payload),
            {"code", "message", "details", "retryable", "request_id"},
        )
        self.assertEqual(payload["code"], "validation_error")
        self.assertIsNone(payload["details"])
        self.assertFalse(payload["retryable"])
        self.assertTrue(payload["request_id"])

    def test_streamed_body_without_content_length_is_counted_incrementally(self):
        import asyncio

        from oauth_investigation_api.api1_body_limit import Api1BodyLimitMiddleware

        async def exercise():
            sent = []
            chunks = iter(
                [
                    {"type": "http.request", "body": b"a" * API1_BODY_LIMIT_BYTES, "more_body": True},
                    {"type": "http.request", "body": b"b", "more_body": True},
                    {"type": "http.request", "body": b"unread", "more_body": False},
                ]
            )
            receive_count = 0

            async def receive():
                nonlocal receive_count
                receive_count += 1
                return next(chunks)

            async def downstream(scope, receive, send):
                raise AssertionError("Oversized streamed body reached route dispatch")

            async def send(message):
                sent.append(message)

            middleware = Api1BodyLimitMiddleware(downstream)
            await middleware(
                {"type": "http", "method": "POST", "path": "/api/v1/investigations", "headers": []},
                receive,
                send,
            )
            self.assertEqual(receive_count, 2)
            self.assertEqual(sent[0]["status"], 422)
            payload = json.loads(sent[1]["body"])
            self.assertEqual(payload["error"]["code"], "validation_error")

        asyncio.run(exercise())


if __name__ == "__main__":
    unittest.main()
