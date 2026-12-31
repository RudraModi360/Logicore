"""Grounding guard for extracted memories (moved out of the deleted v1
``ExtractionWorker`` during the v2 cleanup — the one piece worth keeping).

Rejects bodies with no substantive content (empty, whitespace, or nothing
more than a bare date/timestamp) so a description never promises content
the body lacks. This is a data-integrity check, not content extraction.
"""

from __future__ import annotations

import re


def is_grounded(body: str) -> bool:
    text = (body or "").strip()
    if len(text) < 15:
        return False
    # Strip ISO dates / timestamps and common date words; if nothing of
    # substance remains, the body is just a timestamp -> not grounded.
    residual = re.sub(
        r"\d{4}-\d{2}-\d{2}(?:[ t]\d{2}:\d{2}(?::\d{2})?)?", " ", text, flags=re.I
    )
    residual = re.sub(
        r"\b(today|todays|today's|date|time|timestamp|utc|current|is|the|now|"
        r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
        r"january|february|march|april|may|june|july|august|september|"
        r"october|november|december)\b",
        " ",
        residual,
        flags=re.I,
    )
    residual = re.sub(r"[^a-z0-9]+", "", residual, flags=re.I)
    return len(residual) >= 8
