"""Unit tests for the Stage 6 browser execution policy."""
from __future__ import annotations

import unittest

from oauth_investigation_api.worker.browser_execution import (
    BrowserExecutionError,
    _agent_plan_is_eligible,
    _normalise_visible_text,
    _pending_agent_test_count,
    _plan_claim_sources_valid,
    _safe_browser_url,
    _validate_plan_sources,
)


class BrowserExecutionPolicyTests(unittest.TestCase):
    def agent_plan(self):
        return {
            "test_type": "documentation_verification",
            "test_name": "Verify OAuth flow",
            "plan": {
                "execution_owner": "agent",
                "execution_mode": "read_only_browser",
                "safety_classification": "read_only",
                "requires_credentials": False,
                "requires_user_approval": False,
                "requires_provider_approval": False,
                "source_claim_ids": ["claim-1"],
                "source_refs": [{
                    "source_id": "source-1",
                    "source_url": "https://docs.example/oauth",
                    "content_hash": "a" * 64,
                    "quote": "Use OAuth 2.0 authorization code flow.",
                }],
            },
        }

    def test_only_explicit_read_only_agent_plans_are_eligible(self):
        self.assertTrue(_agent_plan_is_eligible(self.agent_plan()))

    def test_human_review_plan_is_not_agent_executable(self):
        item = self.agent_plan()
        item["plan"]["execution_owner"] = "human"
        item["plan"]["execution_mode"] = "human_read_only_review"
        item["plan"]["safety_classification"] = "human_only"
        item["plan"]["requires_user_approval"] = True
        self.assertFalse(_agent_plan_is_eligible(item))

    def test_plan_requiring_credentials_is_rejected(self):
        item = self.agent_plan()
        item["plan"]["requires_credentials"] = True
        self.assertFalse(_agent_plan_is_eligible(item))

    def test_plan_requiring_provider_approval_is_rejected(self):
        item = self.agent_plan()
        item["plan"]["requires_provider_approval"] = True
        self.assertFalse(_agent_plan_is_eligible(item))

    def test_only_approved_https_host_is_allowed(self):
        self.assertEqual(
            _safe_browser_url("https://docs.example/oauth#section", {"docs.example"}),
            "https://docs.example/oauth",
        )
        for url in (
            "http://docs.example/oauth",
            "https://other.example/oauth",
            "https://user:pass@docs.example/oauth",
            "https://127.0.0.1/private",
            "https://docs.example:8443/oauth",
            "https://docs.example/oauth?client_secret=leak",
        ):
            with self.subTest(url=url):
                with self.assertRaises(BrowserExecutionError):
                    _safe_browser_url(url, {"docs.example"})

    def test_source_must_match_persisted_official_stage_two_record(self):
        item = self.agent_plan()
        source_rows = {
            "source-1": (
                "source-1",
                "https://docs.example/oauth",
                "a" * 64,
                "official",
                "retrieved",
                "documentation_discovery",
            )
        }
        valid, hosts = _validate_plan_sources(item, source_rows)
        self.assertTrue(valid)
        self.assertEqual(hosts, {"docs.example"})

        invalid_rows = {
            "source-1": (
                "source-1",
                "https://docs.example/oauth",
                "a" * 64,
                "community",
                "retrieved",
                "documentation_discovery",
            )
        }
        valid, _ = _validate_plan_sources(item, invalid_rows)
        self.assertFalse(valid)

    def test_plan_claim_ids_must_own_the_cited_source_quotes(self):
        item = self.agent_plan()
        claim_sources = {
            "claim-1": [{
                "source_id": "source-1",
                "source_url": "https://docs.example/oauth",
                "content_hash": "a" * 64,
                "quote": "Use OAuth 2.0 authorization code flow.",
            }]
        }
        self.assertTrue(_plan_claim_sources_valid(item, claim_sources))
        self.assertFalse(_plan_claim_sources_valid(item, {}))

        tampered = self.agent_plan()
        tampered["plan"]["source_refs"][0]["quote"] = "An unrelated statement."
        self.assertFalse(_plan_claim_sources_valid(tampered, claim_sources))

    def test_whitespace_normalisation_for_rendered_text(self):
        self.assertEqual(
            _normalise_visible_text("Use OAuth 2.0\n  authorization   code flow."),
            "Use OAuth 2.0 authorization code flow.",
        )


    def test_pending_count_ignores_prior_terminal_results(self):
        agent_plans = [
            {"test_run_id": f"test-{number}"}
            for number in range(1, 9)
        ]
        results = [
            {"test_run_id": "test-1", "status": "completed"},
            {"test_run_id": "test-2", "status": "failed"},
            *[
                {"test_run_id": f"test-{number}", "status": "completed"}
                for number in range(3, 7)
            ],
        ]
        self.assertEqual(_pending_agent_test_count(agent_plans, results), 2)


if __name__ == "__main__":
    unittest.main()


class EndpointProbeValidationTests(unittest.TestCase):
    def test_only_the_exact_harmless_probe_on_the_provider_domain_is_accepted(self):
        from oauth_investigation_api.worker.browser_execution import _validated_probe_host
        good = "https://github.com/login/oauth/authorize?client_id=oauth-guide-probe-invalid-client&response_type=code&redirect_uri=https%3A%2F%2Fexample.invalid%2Foauth%2Fcallback"
        self.assertEqual(_validated_probe_host({"plan": {"probe_url": good}}, "github.com"), "github.com")
        self.assertIsNone(_validated_probe_host({"plan": {"probe_url": good}}, "gitlab.com"))
        tampered = good.replace("oauth-guide-probe-invalid-client", "real-client")
        self.assertIsNone(_validated_probe_host({"plan": {"probe_url": tampered}}, "github.com"))
        with_state = good + "&state=x"
        self.assertIsNone(_validated_probe_host({"plan": {"probe_url": with_state}}, "github.com"))
        self.assertIsNone(_validated_probe_host({"plan": {}}, "github.com"))


class QuoteMatchNormalisationTests(unittest.TestCase):
    def test_typography_and_markdown_do_not_block_a_match(self):
        from oauth_investigation_api.worker.browser_execution import _normalise_for_match
        quote = _normalise_for_match("Add `hf_oauth: true` to your Space’s metadata — then redeploy.")
        page = _normalise_for_match("Add hf_oauth: true to your Space's metadata - then  redeploy.")
        self.assertIn(quote, page)


class JsonMetadataMatchTests(unittest.TestCase):
    def test_pretty_printed_quote_matches_compact_json_page(self):
        from oauth_investigation_api.worker.browser_execution import (
            _looks_like_json, _normalise_for_match, _squash_json,
        )
        page = '{"issuer":"https:\\/\\/example.com","authorization_endpoint":"https:\\/\\/example.com\\/oidc\\/auth"}'
        quote = '"authorization_endpoint": "https://example.com/oidc/auth"'
        self.assertTrue(_looks_like_json(page))
        self.assertIn(_squash_json(_normalise_for_match(quote)), _squash_json(_normalise_for_match(page)))
