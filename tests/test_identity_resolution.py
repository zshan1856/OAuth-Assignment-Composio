"""Tests for deterministic Application Resolution identity primitives."""
import unittest

from oauth_investigation_api.identity_resolution import (
    IdentityEvidence,
    IdentityEvidenceError,
    normalize_canonical_domain,
    resolve_official_domain,
)


def official(
    domain: str,
    *,
    evidence_type: str = "official_website",
    relationship: str = "official_product_domain",
) -> IdentityEvidence:
    return IdentityEvidence(
        evidence_type=evidence_type,
        source_authority="official",
        verification_status="verified",
        supports="canonical_domain",
        observed_value=domain,
        relationship=relationship,
    )


class CanonicalDomainTests(unittest.TestCase):
    def test_lowercases_and_removes_trailing_root_dot(self):
        self.assertEqual(normalize_canonical_domain("EXAMPLE.COM."), "example.com")

    def test_normalizes_idna_hostname(self):
        self.assertEqual(
            normalize_canonical_domain("bücher.example"),
            "xn--bcher-kva.example",
        )

    def test_preserves_www_without_verified_alias_relationship(self):
        self.assertEqual(normalize_canonical_domain("www.example.com"), "www.example.com")

    def test_collapses_www_only_with_matching_verified_target(self):
        self.assertEqual(
            normalize_canonical_domain(
                "www.example.com",
                verified_www_alias_target="example.com.",
            ),
            "example.com",
        )

    def test_rejects_unrelated_www_alias_target(self):
        with self.assertRaises(IdentityEvidenceError):
            normalize_canonical_domain(
                "www.example.com",
                verified_www_alias_target="other.example",
            )

    def test_preserves_other_subdomains(self):
        self.assertEqual(normalize_canonical_domain("api.example.com"), "api.example.com")


class OfficialEvidenceTests(unittest.TestCase):
    def test_resolves_one_verified_official_product_domain(self):
        result = resolve_official_domain([official("EXAMPLE.COM.")])
        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.canonical_domain, "example.com")
        self.assertEqual(result.identity_key, "domain:v1:example.com")

    def test_user_supplied_url_is_not_independent_proof(self):
        supplied = IdentityEvidence(
            evidence_type="user_supplied_input",
            source_authority="unknown",
            verification_status="not_verified",
            supports="canonical_domain",
            observed_value="example.com",
            relationship="official_product_domain",
        )
        self.assertEqual(
            resolve_official_domain([supplied]).reason,
            "insufficient_identity_evidence",
        )

    def test_composio_mapping_is_supporting_evidence_only(self):
        mapping = IdentityEvidence(
            evidence_type="composio_toolkit_mapping",
            source_authority="third_party",
            verification_status="verified",
            supports="canonical_domain",
            observed_value="example.com",
            relationship="official_product_domain",
        )
        self.assertEqual(
            resolve_official_domain([mapping]).reason,
            "insufficient_identity_evidence",
        )

    def test_conflicting_domains_at_same_highest_precedence_require_review(self):
        result = resolve_official_domain(
            [official("example.com"), official("example.org")]
        )
        self.assertEqual(result.status, "needs_review")
        self.assertIsNone(result.identity_key)
        self.assertEqual(result.reason, "conflicting_identity_evidence")

    def test_official_website_outranks_conflicting_developer_documentation(self):
        result = resolve_official_domain([
            official("example.com", evidence_type="official_website"),
            official(
                "developer.example.net",
                evidence_type="official_developer_documentation",
            ),
        ])
        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.canonical_domain, "example.com")
        self.assertEqual(result.identity_key, "domain:v1:example.com")

    def test_homepage_linked_developer_documentation_can_establish_domain(self):
        result = resolve_official_domain([
            official(
                "example.com",
                evidence_type="official_developer_documentation",
                relationship="officially_linked_developer_documentation",
            )
        ])
        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.canonical_domain, "example.com")
        self.assertEqual(result.identity_key, "domain:v1:example.com")

    def test_developer_documentation_outranks_corporate_legal_evidence(self):
        result = resolve_official_domain([
            official(
                "docs.example.com",
                evidence_type="official_developer_documentation",
            ),
            official(
                "example.org",
                evidence_type="official_corporate_or_legal_page",
            ),
        ])
        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.canonical_domain, "docs.example.com")

    def test_malformed_highest_precedence_evidence_fails_closed(self):
        result = resolve_official_domain([
            official("not a domain", evidence_type="official_website"),
            official(
                "example.com",
                evidence_type="official_developer_documentation",
            ),
        ])
        self.assertEqual(result.status, "needs_review")
        self.assertEqual(result.reason, "conflicting_identity_evidence")

    def test_verified_canonical_host_proves_www_alias(self):
        result = resolve_official_domain([
            official("www.example.com", relationship="official_product_domain"),
            official("example.com", relationship="official_canonical_host"),
        ])
        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.canonical_domain, "example.com")
        self.assertEqual(result.identity_key, "domain:v1:example.com")

    def test_www_is_not_collapsed_without_canonical_host_evidence(self):
        result = resolve_official_domain([official("www.example.com")])
        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.canonical_domain, "www.example.com")

    def test_www_is_not_collapsed_when_canonical_host_evidence_conflicts(self):
        result = resolve_official_domain([
            official("www.example.com", relationship="official_product_domain"),
            official("example.com", relationship="official_canonical_host"),
            official("example.org", relationship="official_canonical_host"),
        ])
        self.assertEqual(result.status, "needs_review")
        self.assertEqual(result.reason, "conflicting_identity_evidence")

    def test_conflicting_verified_official_domains_require_review(self):
        result = resolve_official_domain(
            [official("example.com"), official("example.org")]
        )
        self.assertEqual(result.status, "needs_review")
        self.assertIsNone(result.identity_key)
        self.assertEqual(result.reason, "conflicting_identity_evidence")

    def test_malformed_verified_domain_requires_review(self):
        result = resolve_official_domain([official("not a domain")])
        self.assertEqual(result.status, "needs_review")
        self.assertEqual(result.reason, "conflicting_identity_evidence")


if __name__ == "__main__":
    unittest.main()
