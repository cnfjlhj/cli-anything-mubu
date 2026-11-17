"""Resolve Markdown references without guessing cloud targets for local notes."""
from __future__ import annotations

import posixpath
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

SAFE_LINK_SCHEMES = {"http", "https", "mailto", "tel"}


def safe_link(url: str) -> bool:
    """Allow ordinary links, never executable schemes or credential-bearing URLs."""
    if any(ord(character) < 32 for character in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme.lower() not in SAFE_LINK_SCHEMES:
        return False
    if parts.scheme.lower() in {"http", "https"}:
        return bool(parts.hostname) and parts.username is None and parts.password is None
    return bool(parts.path)


def resolve_reference(reference: str, *, base_url: str | None = None,
                      link_map: dict[str, str] | None = None) -> str | None:
    """Resolve an explicit mapping or web base, leaving unknown local refs unknown.

    A missing mapping is not a reason to reject the containing document. Callers
    retain its label and original reference and include an actionable warning.
    """
    try:
        parts = urlsplit(reference)
    except ValueError:
        return None
    mapping = link_map or {}
    normalized = posixpath.normpath(unquote(parts.path))
    candidates = (reference, unquote(reference), normalized, "./" + normalized)
    key = next((candidate for candidate in candidates if candidate in mapping), None)
    if key is not None:
        target = mapping[key]
        if not safe_link(target):
            raise ValueError(f"link mapping must use a safe absolute URL: {reference}")
        if key in {normalized, "./" + normalized}:
            destination = urlsplit(target)
            target = urlunsplit((destination.scheme, destination.netloc, destination.path,
                                 destination.query or parts.query, destination.fragment or parts.fragment))
        return target
    if parts.scheme:
        return reference if safe_link(reference) else None
    if base_url is not None:
        base = urlsplit(base_url)
        if base.scheme.lower() not in {"http", "https"} or not safe_link(base_url):
            raise ValueError("base_url must be an absolute http(s) URL without credentials")
        candidate = urljoin(base_url, reference)
        return candidate if safe_link(candidate) else None
    if parts.netloc:
        candidate = "https:" + reference
        return candidate if safe_link(candidate) else None
    return None
