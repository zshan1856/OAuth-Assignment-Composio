"""Regression tests for optional sensitive-query rejection on safe redirects."""
from __future__ import annotations

import unittest

from oauth_investigation_api.worker.safe_http import (
    WorkerFetchError,
    _normalize_redirect_target,
)


class SafeRedirectQueryPolicyTests(unittest.TestCase):
    def test_browser_policy_rejects_sensitive_query_on_redirect(self):
        with self.assertRaises(WorkerFetchError) as caught:
            _normalize_redirect_target(
                "https://docs.example/oauth",
                "/callback?client_secret=not-for-logging",
                frozenset({"docs.example"}),
                reject_sensitive_query=True,
            )
        self.assertEqual(caught.exception.reason_code, "redirect_sensitive_query_rejected")

    def test_browser_policy_rejects_oauth_code_query_on_redirect(self):
        with self.assertRaises(WorkerFetchError) as caught:
            _normalize_redirect_target(
                "https://docs.example/oauth",
                "/callback?code=authorization-code",
                frozenset({"docs.example"}),
                reject_sensitive_query=True,
            )
        self.assertEqual(caught.exception.reason_code, "redirect_sensitive_query_rejected")

    def test_non_sensitive_redirect_query_remains_allowed(self):
        self.assertEqual(
            _normalize_redirect_target(
                "https://docs.example/oauth",
                "/setup?locale=en",
                frozenset({"docs.example"}),
                reject_sensitive_query=True,
            ),
            "https://docs.example/setup?locale=en",
        )

    def test_existing_callers_keep_their_default_redirect_behavior(self):
        self.assertEqual(
            _normalize_redirect_target(
                "https://docs.example/oauth",
                "/callback?code=legacy",
                frozenset({"docs.example"}),
            ),
            "https://docs.example/callback?code=legacy",
        )


if __name__ == "__main__":
    unittest.main()
