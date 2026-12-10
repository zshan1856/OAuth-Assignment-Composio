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
_EVIDENCE_PRECEDENCE = {
    "official_website": 1,
    "official_developer_documentation": 2,
    "official_corporate_or_legal_page": 3,
}
VERIFIED_DOMAIN_RELATIONSHIPS = frozenset(
    {
        "official_product_domain",
        "official_canonical_host",
        # Developer documentation is authoritative for identity only when
        # the verified product homepage explicitly links to it.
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


def _normalized_evidence_domain(item: IdentityEvidence) -> str:
    return normalize_canonical_domain(item.observed_value)


def resolve_official_domain(
    evidence: Iterable[IdentityEvidence],
) -> DomainResolution:
    """Resolve a domain using the approved evidence precedence.

    Verified official website evidence outranks official developer
    documentation, which outranks official corporate/legal evidence. Conflicts
    within the highest available evidence tier require review; lower-ranked
    evidence cannot override a higher-ranked decision. A www hostname is
    collapsed only when a separate verified official_canonical_host record
    explicitly establishes its non-www target.
    """
    verified: list[tuple[int, IdentityEvidence]] = []
    for item in evidence:
        if _is_verified_official_domain_evidence(item):
            verified.append((_EVIDENCE_PRECEDENCE[item.evidence_type], item))

    if not verified:
        return DomainResolution(
            status="needs_review",
            canonical_domain=None,
            identity_key=None,
            reason="insufficient_identity_evidence",
        )

    # A verified canonical-host relationship can prove that www is an alias.
    # It does not authorize collapsing arbitrary subdomains.
    canonical_hosts: set[str] = set()
    for _, item in verified:
        if item.relationship != "official_canonical_host":
            continue
        try:
            canonical_hosts.add(normalize_canonical_domain(item.observed_value))
        except ValueError:
            continue

    by_precedence: dict[int, list[tuple[IdentityEvidence, str]]] = {}
    malformed_by_precedence: set[int] = set()
    for rank, item in verified:
        try:
            domain = _normalized_evidence_domain(item)
            if domain.startswith("www."):
                alias_target = domain.removeprefix("www.")
                if canonical_hosts == {alias_target}:
                    domain = normalize_canonical_domain(
                        domain,
                        verified_www_alias_target=alias_target,
                    )
            by_precedence.setdefault(rank, []).append((item, domain))
        except ValueError:
            malformed_by_precedence.add(rank)

    highest_rank = min(
        set(by_precedence) | malformed_by_precedence
    )
    if highest_rank in malformed_by_precedence:
        return DomainResolution(
            status="needs_review",
            canonical_domain=None,
            identity_key=None,
            reason="conflicting_identity_evidence",
        )

    highest_domains = {
        domain for _, domain in by_precedence.get(highest_rank, [])
    }
    if len(highest_domains) != 1:
        return DomainResolution(
            status="needs_review",
            canonical_domain=None,
            identity_key=None,
            reason="conflicting_identity_evidence",
        )

    domain = next(iter(highest_domains))
    return DomainResolution(
        status="resolved",
        canonical_domain=domain,
        identity_key=f"domain:v1:{domain}",
        reason="verified_official_domain",
    )
