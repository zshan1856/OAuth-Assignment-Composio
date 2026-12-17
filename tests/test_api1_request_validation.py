"""API 1 request validation tests; no network access."""
import json
import unittest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from oauth_investigation_api.api1_body_limit import API1_BODY_LIMIT_BYTES
from oauth_investigation_api.api1_input_classification import classify_application_input
from oauth_investigation_api.api1_models import InvestigationCreateRequest
from oauth_investigation_api.app import create_app

class Api1RequestModelTests(unittest.TestCase):
    def payload(self, **updates):
        value = {"application_name": "Example Application", "official_website_url": "https://example.com/"}
        value.update(updates)
        return value

    def test_accepts_required_fields_and_optional_scenario(self):
        parsed = InvestigationCreateRequest.model_validate(self.payload())
        self.assertEqual(parsed.application_name, "Example Application")
        self.assertIsNone(parsed.scenario_description)
        self.assertEqual(parsed.official_website_url_classification.normalized_url, "https://example.com/")

    def test_preserves_exact_submitted_name_and_homepage_separately_from_normalized_url(self):
        name = "  Example Application  "
        homepage = "  HTTPS://Example.COM:443/path#section  "
        parsed = InvestigationCreateRequest.model_validate(self.payload(application_name=name, official_website_url=homepage))
        self.assertEqual(parsed.application_name, name)
        self.assertEqual(parsed.official_website_url, homepage)
        self.assertEqual(parsed.official_website_url_classification.normalized_url, "https://example.com/path")

    def test_rejects_missing_required_fields(self):
        for value in ({"application_name": "Example"}, {"official_website_url": "https://example.com/"}):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                InvestigationCreateRequest.model_validate(value)

    def test_rejects_blank_required_fields(self):
        for field in ("application_name", "official_website_url"):
            for value in ("", " ", "\t\n"):
                with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                    InvestigationCreateRequest.model_validate(self.payload(**{field: value}))

    def test_rejects_required_fields_over_2048_characters(self):
        for field, value in (("application_name", "a" * 2049), ("official_website_url", "https://" + "a" * 2050 + ".com")):
            with self.subTest(field=field), self.assertRaises(ValidationError):
                InvestigationCreateRequest.model_validate(self.payload(**{field: value}))

    def test_accepts_scenario_at_4000_and_rejects_4001(self):
        accepted = "s" * 4000
        parsed = InvestigationCreateRequest.model_validate(self.payload(scenario_description=accepted))
        self.assertEqual(parsed.scenario_description, accepted)
        with self.assertRaises(ValidationError):
            InvestigationCreateRequest.model_validate(self.payload(scenario_description=accepted + "s"))

    def test_rejects_unknown_fields_and_non_string_values(self):
        with self.assertRaises(ValidationError):
            InvestigationCreateRequest.model_validate(self.payload(unexpected="value"))
        with self.assertRaises(ValidationError):
            InvestigationCreateRequest.model_validate(self.payload(application_name=123))

    def test_rejects_invalid_homepage_urls(self):
        invalid = ("ftp://example.com", "file:///etc/passwd", "javascript:alert(1)", "data:text/plain,x", "gopher://example.com", "https://user:pass@example.com", "https://127.0.0.1", "https://[::1]", "https://example.com:8443", "https://example.com:", "https://exa mple.com", "https://example.com\\\\path", "https://example.com/%ZZ", "https://example..com", "https://127.1")
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                InvestigationCreateRequest.model_validate(self.payload(official_website_url=value))

    def test_bare_domains_and_http_are_accepted_as_https(self):
        for typed, normalized in (
            ("cal.com", "https://cal.com/"),
            ("www.cal.com/", "https://www.cal.com/"),
            ("  cal.com/docs ", "https://cal.com/docs"),
            ("http://example.com", "https://example.com/"),
        ):
            with self.subTest(typed=typed):
                parsed = InvestigationCreateRequest.model_validate(self.payload(official_website_url=typed))
                self.assertEqual(parsed.official_website_url_classification.normalized_url, normalized)
        for typed in ("localhost:8080", "127.0.0.1", "cal", "/cal.com"):
            with self.subTest(typed=typed), self.assertRaises(ValidationError):
                InvestigationCreateRequest.model_validate(self.payload(official_website_url=typed))

class Api1InputClassificationTests(unittest.TestCase):
    def test_https_homepage_normalization_remains_syntax_only(self):
        parsed = classify_application_input("  HTTPS://Example.COM:443/path?q=x#section  ")
        self.assertEqual(parsed.kind, "url")
        self.assertEqual(parsed.normalized_url, "https://example.com/path?q=x")

    def test_idna_hostname_normalization(self):
        self.assertEqual(classify_application_input("https://bücher.de").normalized_url, "https://xn--bcher-kva.de/")

class Api1BodyLimitTests(unittest.TestCase):
    def test_body_one_byte_over_8_kib_is_rejected(self):
        with TestClient(create_app()) as client:
            response = client.post("/api/v1/investigations", content=b" " * (API1_BODY_LIMIT_BYTES + 1), headers={"Content-Type": "application/json", "Authorization": "Bearer " + "A" * 43})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")

    def test_body_at_8_kib_reaches_fastapi_validation(self):
        with TestClient(create_app()) as client:
            response = client.post("/api/v1/investigations", content=b" " * API1_BODY_LIMIT_BYTES, headers={"Content-Type": "application/json", "Authorization": "Bearer " + "A" * 43})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")

if __name__ == "__main__":
    unittest.main()
