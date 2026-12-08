"""Shared hostname and public-address policy for API and worker egress."""

from __future__ import annotations

import ipaddress

import idna


_IPV6_TRANSLATION_NETWORKS = (
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("64:ff9b:1::/48"),
)


def normalize_dns_hostname(hostname: str) -> str:
    """Validate and canonicalize a DNS hostname without accepting IP literals."""
    if not isinstance(hostname, str) or not hostname:
        raise ValueError("Invalid DNS hostname.")
    if "%" in hostname or ":" in hostname or "[" in hostname or "]" in hostname:
        raise ValueError("Invalid DNS hostname.")
    if hostname.endswith(".."):
        raise ValueError("Invalid DNS hostname.")

    candidate = hostname[:-1] if hostname.endswith(".") else hostname
    if not candidate:
        raise ValueError("Invalid DNS hostname.")

    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        pass
    else:
        raise ValueError("IP-literal hosts are not permitted.")

    try:
        normalized = idna.encode(
            candidate,
            uts46=True,
            std3_rules=True,
        ).decode("ascii").lower()
    except idna.IDNAError:
        raise ValueError("Invalid DNS hostname.") from None

    if len(normalized) > 253:
        raise ValueError("Invalid DNS hostname.")
    labels = normalized.split(".")
    if any(not label or len(label) > 63 for label in labels):
        raise ValueError("Invalid DNS hostname.")
    return normalized


def is_public_unicast_address(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    """Accept only globally routable unicast addresses allowed by the frozen policy."""
    if not address.is_global:
        return False
    if (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    ):
        return False

    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return False
        if address.sixtofour is not None or address.teredo is not None:
            return False
        if any(address in network for network in _IPV6_TRANSLATION_NETWORKS):
            return False
        if address.is_site_local:
            return False

    return True
