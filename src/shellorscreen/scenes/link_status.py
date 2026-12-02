"""Classify explicit link-access conclusions without negation substring traps."""
from __future__ import annotations

import re


_POSITIVE = (
    re.compile(r"(?<!not )\baccessible\b"),
    re.compile(r"\bcan\s+(?:open|access|reach|view)\b"),
    re.compile(r"(?<!not )\bworking\b"),
    re.compile(r"(?<!not )\b(?:valid|reachable|live)\b"),
    re.compile(r"\bnot\s+(?:broken|dead)\b"),
)
_NEGATIVE = (
    re.compile(r"\binaccessible\b"),
    re.compile(r"\b(?:cannot|can\s+not|can't|unable\s+to)\s+(?:open|access|reach|view)\b"),
    re.compile(r"\bnot\s+(?:working|accessible|reachable|valid|live)\b"),
    re.compile(r"\b(?:doesn't|does\s+not|isn't|is\s+not)\s+(?:work|working|accessible|reachable|valid|live)\b"),
    re.compile(r"(?<!not )\b(?:broken|dead)\b"),
    re.compile(r"\b404\b"),
)


def classify_access_status(text: str | None) -> str:
    """Return accessible, inaccessible, ambiguous, or mentioned-without-status."""
    value = " ".join((text or "").casefold().split())
    positive = any(pattern.search(value) for pattern in _POSITIVE)
    negative = any(pattern.search(value) for pattern in _NEGATIVE)
    if positive and negative:
        return "ambiguous"
    if positive:
        return "accessible"
    if negative:
        return "inaccessible"
    return "mentioned-without-status"
