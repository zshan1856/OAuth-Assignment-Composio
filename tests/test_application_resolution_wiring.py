"""Environment-driven verifier wiring tests for Application Resolution."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from oauth_investigation_api.worker.application_resolution import ApplicationResolutionStage
from oauth_investigation_api.worker.official_identity import OfficialIdentityVerifier


class ApplicationResolutionVerifierWiringTests(unittest.TestCase):
    def test_no_api_key_keeps_new_identity_discovery_disabled(self):
        with patch.dict(os.environ, {}, clear=True):
            stage = ApplicationResolutionStage(object())
        self.assertIsNone(stage.identity_verifier)

    def test_api_key_enables_default_official_identity_verifier(self):
        with patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": "synthetic-test-key",
                "OPENAI_IDENTITY_SEARCH_MODEL": "gpt-6.2-astra",
            },
            clear=True,
        ):
            stage = ApplicationResolutionStage(object())

        self.assertIsInstance(stage.identity_verifier, OfficialIdentityVerifier)

    def test_explicit_none_disables_verifier_even_when_api_key_exists(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic-test-key"}, clear=True):
            stage = ApplicationResolutionStage(object(), identity_verifier=None)

        self.assertIsNone(stage.identity_verifier)

    def test_explicit_verifier_is_preserved(self):
        verifier = object()
        with patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic-test-key"}, clear=True):
            stage = ApplicationResolutionStage(object(), identity_verifier=verifier)

        self.assertIs(stage.identity_verifier, verifier)


if __name__ == "__main__":
    unittest.main()
