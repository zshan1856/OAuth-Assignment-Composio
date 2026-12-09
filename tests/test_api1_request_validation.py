"""API 1 request validation and URL classification tests; no network access."""

import json
import unittest

from fastapi.testclient import TestClient
from pydantic import ValidationError

from oauth_investigation_api.api1_body_limit import API1_BODY_LIMIT_BYTES
from oauth_investigation_api.api1_input_classification import classify_application_input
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
        self.assertEqual(parsed.application_input_classification.kind, "name")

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

    def test_invalid_explicit_url_is_a_request_validation_error(self):
        for value in (
            "http://example.com",
            "ftp://example.com",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "data:text/plain,hello",
            "gopher://example.com",
            "mailto:user@example.com",
            "custom://example.com",
            "http:example.com",
            "ftp:example.com",
            "file:/etc/passwd",
            "https:example.com",
            "https:/example.com",
            "https://",
            "https://user:password@example.com",
            "https://@example.com",
            "https://127.0.0.1",
            "https://192.0.2.1",
            "https://[::1]",
            "https://example.com:8443",
            "https://example.com:",
            "https://example.com:abc",
            "https://exa mple.com",
            "https://example.com\\path",
            "https://%65xample.com",
            "https://example.com/%ZZ",
            "https://example..com",
            "https://-example.com",
            "https://example-.com",
            "https://127.1",
            "https://0x7f000001",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    InvestigationCreateRequest.model_validate(
                        {"application_input": value}
                    )


class Api1InputClassificationTests(unittest.TestCase):
    def test_scheme_less_values_remain_application_names(self):
        for value in (
            "example.com",
            "www.example.com/path",
            "Example Application",
            "Salesforce: CRM",
            "Custom: internal tool",
            "  example.com  ",
            "example.com:8080/path",
            "localhost:8080",
        ):
            with self.subTest(value=value):
                result = classify_application_input(value)
                self.assertEqual(result.kind, "name")
                self.assertIsNone(result.normalized_url)

    def test_normalizes_https_scheme_host_default_port_and_fragment(self):
        result = classify_application_input(
            "  HTTPS://Example.COM:443/path?q=private#section  "
        )
        self.assertEqual(result.kind, "url")
        self.assertEqual(
            result.normalized_url,
            "https://example.com/path?q=private",
        )

    def test_idna_normalizes_unicode_hostname(self):
        result = classify_application_input("https://bücher.de")
        self.assertEqual(result.normalized_url, "https://xn--bcher-kva.de/")

    def test_idna_uses_nontransitional_idna2008_mapping(self):
        result = classify_application_input("https://faß.de")
        self.assertEqual(result.normalized_url, "https://xn--fa-hia.de/")

    def test_preserves_original_submitted_value_separately(self):
        submitted = "  HTTPS://Example.COM:443/path#fragment  "
        request = InvestigationCreateRequest.model_validate(
            {"application_input": submitted}
        )
        self.assertEqual(request.application_input, submitted)
        self.assertEqual(
            request.application_input_classification.normalized_url,
            "https://example.com/path",
        )

    def test_rejects_ipv4_and_ipv6_literals_even_if_public(self):
        for value in (
            "https://8.8.8.8",
            "https://[2001:4860:4860::8888]",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    classify_application_input(value)


class Api1BodyLimitTests(unittest.TestCase):
    def test_body_at_exact_8_kib_limit_reaches_routing(self):
        body = b" " * API1_BODY_LIMIT_BYTES
        with TestClient(create_app()) as client:
            response = client.post(
                "/api/v1/investigations",
                content=body,
                headers={"Content-Type": "application/json", "Authorization": "Bearer " + "A" * 43},
            )
        # The route is now registered. This blank, non-JSON body reaches FastAPI
        # parsing and is rejected by the shared validation envelope, not the
        # middleware's oversized-body branch.
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")

    def test_body_one_byte_over_8_kib_is_rejected_before_route_dispatch(self):
        body = b" " * (API1_BODY_LIMIT_BYTES + 1)
        with TestClient(create_app()) as client:
            response = client.post(
                "/api/v1/investigations",
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + "A" * 43,
                },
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
