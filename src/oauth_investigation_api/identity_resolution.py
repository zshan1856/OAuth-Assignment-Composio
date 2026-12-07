"""Deterministic identity-evidence primitives for Application Resolution.

This module deliberately does not perform network I/O, invoke an LLM, read or
write PostgreSQL, or create a canonical application. It validates the narrow
identity rules that later stage orchestration must enforce.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .network_policy import normalize_dns_hostname


OFFICIAL_EVIDENCE_TYPES = frozenset(
    {
        "official_website",
        "official_developer_documentation",
        "official_corporate_or_legal_page",
    }
)
VERIFIED_DOMAIN_RELATIONSHIPS = frozenset(
    {
        "official_product_domain",
        "official_canonical_host",
        "officially_linked_developer_documentation",
    }
)


class IdentityEvidenceError(ValueError):
    """Evidence cannot safely establish the requested canonical identity."""


@dataclass(frozen=True)
class IdentityEvidence:
    """Minimal, validated evidence attributes used for identity decisions."""

    evidence_type: str
    source_authority: str
    verification_status: str
    supports: str
    observed_value: str
    relationship: str


@dataclass(frozen=True)
class DomainResolution:
    """Deterministic outcome of evaluating official-domain evidence."""

    status: str
    canonical_domain: str | None
    identity_key: str | None
    reason: str


def normalize_canonical_domain(
    hostname: str,
    *,
    verified_www_alias_target: str | None = None,
) -> str:
    """Normalize a verified hostname; collapse www only with explicit proof.

    A trailing DNS root dot and IDNA casing are normalized by the shared network
    policy. Subdomains are otherwise preserved. A supplied www alias target is
    accepted only when it is exactly the hostname with the leading www removed.
    """
    normalized = normalize_dns_hostname(hostname)
    if not normalized.startswith("www."):
        if verified_www_alias_target is not None:
            raise IdentityEvidenceError(
                "A www alias target was supplied for a hostname without www."
            )
        return normalized

    if verified_www_alias_target is None:
        return normalized

    target = normalize_dns_hostname(verified_www_alias_target)
    expected = normalized.removeprefix("www.")
    if target != expected:
        raise IdentityEvidenceError(
            "The verified www alias target does not match the corresponding hostname."
        )
    return target


def _is_verified_official_domain_evidence(item: IdentityEvidence) -> bool:
    return (
        item.evidence_type in OFFICIAL_EVIDENCE_TYPES
        and item.source_authority == "official"
        and item.verification_status == "verified"
        and item.supports == "canonical_domain"
        and item.relationship in VERIFIED_DOMAIN_RELATIONSHIPS
    )


def resolve_official_domain(
    evidence: Iterable[IdentityEvidence],
) -> DomainResolution:
    """Resolve one canonical domain only from verified official product evidence.

    Names, submitted URLs, aliases, Composio mappings and LLM hypotheses are
    deliberately ignored as independent proof. More than one verified official
    product domain is a conflict and must be sent to human review.
    """
    verified_domains: set[str] = set()
    malformed_official_evidence = False

    for item in evidence:
        if not _is_verified_official_domain_evidence(item):
            continue
        try:
            domain = normalize_dns_hostname(item.observed_value)
        except ValueError:
            malformed_official_evidence = True
            continue
        verified_domains.add(domain)

    if len(verified_domains) > 1:
        return DomainResolution(
            status="needs_review",
            canonical_domain=None,
            identity_key=None,
            reason="conflicting_identity_evidence",
        )

    if malformed_official_evidence:
        return DomainResolution(
            status="needs_review",
            canonical_domain=None,
            identity_key=None,
            reason="conflicting_identity_evidence",
        )

    if not verified_domains:
        return DomainResolution(
            status="needs_review",
            canonical_domain=None,
            identity_key=None,
            reason="insufficient_identity_evidence",
        )

    domain = next(iter(verified_domains))
    return DomainResolution(
        status="resolved",
        canonical_domain=domain,
        identity_key=f"domain:v1:{domain}",
        reason="verified_official_domain",
    )
