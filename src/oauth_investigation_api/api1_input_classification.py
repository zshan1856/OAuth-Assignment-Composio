"""Deterministic API 1 application-input classification and URL normalization.

This module performs syntax-only processing. It never resolves DNS, opens sockets,
fetches remote content, or authorizes a later worker connection.
"""

from dataclasses import dataclass
import ipaddress
import re

import idna
from urllib.parse import urlsplit, urlunsplit


_SCHEME_PREFIX = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
_VALID_DNS_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_BAD_PERCENT_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_LEGACY_NUMERIC_LABEL = re.compile(r"^(?:[0-9]+|0x[0-9a-f]+)$", re.IGNORECASE)
_NON_HTTPS_SCHEMES = {
    "about",
    "blob",
    "data",
    "file",
    "ftp",
    "gopher",
    "http",
    "javascript",
    "mailto",
    "ssh",
    "tel",
    "ws",
    "wss",
}


@dataclass(frozen=True)
class ApplicationInputClassification:
    """Syntax-only classification result; original input is held separately."""

    kind: str
    normalized_url: str | None = None


def _looks_like_legacy_ip_literal(hostname: str) -> bool:
    """Reject numeric host spellings some URL stacks interpret as IPv4 literals."""
    labels = hostname.rstrip(".").split(".")
    return bool(labels) and all(_LEGACY_NUMERIC_LABEL.fullmatch(label) for label in labels)


def _normalize_https_url(value: str) -> str:
    """Validate and normalize an explicitly supplied HTTPS URL without network I/O."""
    if not value[:8].lower() == "https://":
        raise ValueError("HTTPS URLs must use the https:// authority form")

    # Backslashes and embedded whitespace/control characters are ambiguous across
    # URL parsers and browser/network stacks. Outer whitespace was trimmed by caller.
    if any(character.isspace() or ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise ValueError("URL contains whitespace or control characters")
    if "\\" in value:
        raise ValueError("URL contains a backslash")
    if _BAD_PERCENT_ESCAPE.search(value):
        raise ValueError("URL contains an invalid percent escape")

    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
        username = parsed.username
        password = parsed.password
    except ValueError as exc:
        raise ValueError("URL authority is malformed") from exc

    if parsed.scheme.lower() != "https" or not parsed.netloc or not hostname:
        raise ValueError("URL must contain an HTTPS hostname")
    if username is not None or password is not None or "@" in parsed.netloc:
        raise ValueError("URL user information is not permitted")
    if parsed.netloc.endswith(":"):
        raise ValueError("An empty URL port is not permitted")
    if "%" in hostname:
        raise ValueError("Percent-encoded hostnames are not permitted")
    if port not in (None, 443):
        raise ValueError("Only the default HTTPS port is permitted")

    # IP literals are rejected even when globally routable. Numeric shorthand
    # spellings are rejected too, avoiding parser-dependent IPv4 interpretation.
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise ValueError("IP-literal hosts are not permitted")
    if _looks_like_legacy_ip_literal(hostname):
        raise ValueError("Numeric IP-literal host spellings are not permitted")

    try:
        ascii_hostname = idna.encode(
            hostname,
            uts46=True,
            std3_rules=True,
        ).decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError("Hostname is not valid IDNA") from exc

    if len(ascii_hostname) > 253:
        raise ValueError("Hostname exceeds the DNS name length limit")
    if ascii_hostname.endswith(".."):
        raise ValueError("Hostname has multiple terminal dots")
    labels = ascii_hostname.rstrip(".").split(".")
    if not labels or any(not _VALID_DNS_LABEL.fullmatch(label) for label in labels):
        raise ValueError("Hostname contains an invalid DNS label")

    # A terminal DNS root dot is retained. Explicit :443 is removed because it
    # is the default HTTPS port. The query is preserved for fetching but must
    # never be included in logs; fragments are never sent in HTTP requests.
    normalized = urlunsplit(
        (
            "https",
            ascii_hostname,
            parsed.path or "/",
            parsed.query,
            "",
        )
    )
    return normalized


def classify_application_input(value: str) -> ApplicationInputClassification:
    """Treat scheme-less input as a name; normalize only explicit HTTPS URLs.

    Outer whitespace is ignored for classification/parsing, while callers retain
    the exact original value for submitted_input persistence and idempotency.
    Known non-HTTPS URI schemes and other scheme:// forms are rejected rather
    than fetched. An ordinary colon-bearing application name remains a name.
    """
    candidate = value.strip()
    if not candidate:
        raise ValueError("application_input must not be blank")

    scheme_match = _SCHEME_PREFIX.match(candidate)
    if scheme_match is None:
        return ApplicationInputClassification(kind="name")

    scheme = scheme_match.group(1).lower()
    remainder = candidate[scheme_match.end():]

    # A colon in an ordinary application name (for example, "Salesforce: CRM")
    # is not enough to infer a URL. Treat scheme:// forms as explicit URLs, and
    # reject known non-HTTPS URI schemes even when they do not use // (data:,
    # javascript:, file:, etc.). A bare host:port remains a name.
    if scheme == "https":
        normalized_url = _normalize_https_url(candidate)
        return ApplicationInputClassification(
            kind="url",
            normalized_url=normalized_url,
        )
    if scheme in _NON_HTTPS_SCHEMES or remainder.startswith("//"):
        raise ValueError("Only explicitly supplied HTTPS URLs are supported")

    return ApplicationInputClassification(kind="name")
