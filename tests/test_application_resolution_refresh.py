"""Unit tests for filling a reused application's missing docs starting page."""
from __future__ import annotations

import unittest
from uuid import uuid4

from oauth_investigation_api.worker.application_resolution import (
    ApplicationResolutionStage,
    VerifiedApplicationIdentity,
)


def _record(evidence_type, url, relationship):
    return {
        "evidence_id": f"{evidence_type}-1",
        "evidence_type": evidence_type,
        "source_url": url,
        "source_title": "Title",
        "source_authority": "official",
        "verification_status": "verified",
        "supports": "canonical_domain",
        "observed_value": "huggingface.co",
        "relationship": relationship,
        "retrieved_at": "2026-12-12T00:00:00Z",
        "content_hash": None,
        "notes": "test",
    }


class FakeConnection:
    def __init__(self):
        self.calls = []

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        return self


class RefreshMissingDeveloperUrlTests(unittest.TestCase):
    def setUp(self):
        self.website = _record("official_website", "https://huggingface.co/", "official_product_domain")
        self.candidate = {
            "id": uuid4(),
            "canonical_domain": "huggingface.co",
            "developer_url": None,
            "metadata": {"identity_policy_version": "domain.v1", "identity_evidence": [self.website]},
        }
        self.docs = _record(
            "official_developer_documentation",
            "https://huggingface.co/docs/hub/oauth",
            "officially_linked_developer_documentation",
        )
        self.identity = VerifiedApplicationIdentity(
            canonical_name="Huggingface",
            website_url="https://huggingface.co/",
            developer_url="https://huggingface.co/docs/hub/oauth",
            evidence=(self.website, self.docs),
        )

    def test_fills_missing_developer_url_and_appends_docs_evidence(self):
        connection = FakeConnection()
        evidence = ApplicationResolutionStage._refresh_missing_developer_url(
            connection, self.candidate, self.identity
        )
        self.assertEqual(evidence, [self.website, self.docs])
        self.assertEqual(len(connection.calls), 1)
        sql, params = connection.calls[0]
        self.assertIn("developer_url IS NULL", sql)
        self.assertEqual(params[0], "https://huggingface.co/docs/hub/oauth")

    def test_never_overwrites_existing_developer_url(self):
        connection = FakeConnection()
        candidate = {**self.candidate, "developer_url": "https://huggingface.co/docs"}
        self.assertIsNone(ApplicationResolutionStage._refresh_missing_developer_url(
            connection, candidate, self.identity
        ))
        self.assertEqual(connection.calls, [])

    def test_ignores_docs_on_another_domain(self):
        connection = FakeConnection()
        candidate = {**self.candidate, "canonical_domain": "other.example"}
        self.assertIsNone(ApplicationResolutionStage._refresh_missing_developer_url(
            connection, candidate, self.identity
        ))
        self.assertEqual(connection.calls, [])


if __name__ == "__main__":
    unittest.main()


class CompactNameTests(unittest.TestCase):
    def test_spacing_and_punctuation_variants_match(self):
        from oauth_investigation_api.worker.application_resolution import _compact_name
        self.assertEqual(_compact_name("Hugging Face"), _compact_name("Huggingface"))
        self.assertEqual(_compact_name("hugging-face"), _compact_name("HuggingFace"))
        self.assertNotEqual(_compact_name("Hugging Face"), _compact_name("GitHub"))
