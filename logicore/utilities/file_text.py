"""Text-file decoding/encoding that preserves newline style and a UTF-8 BOM.

Ported from context_agent/utilities/file_text.py.
"""

from __future__ import annotations

from typing import Tuple


class TextFileError(ValueError):
    """Raised when a file cannot safely be decoded as UTF-8 text."""


def decode_text_file(path: str) -> Tuple[str, str, bool]:
    """Return ``(text with \\n endings, original newline style, had_bom)``.

    Refuses binary files (NUL byte in first 8 KiB) and invalid UTF-8 to avoid
    silent corruption during edits or overwrites.
    """
    with open(path, "rb") as handle:
        raw = handle.read()
    if b"\x00" in raw[:8192]:
        raise TextFileError("binary file; cannot edit as text")
    bom = raw.startswith(b"\xef\xbb\xbf")
    if bom:
        raw = raw[3:]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TextFileError(
            "file is not valid UTF-8; refusing to edit it to avoid corruption"
        ) from exc
    crlf = text.count("\r\n")
    newline = "\r\n" if crlf > text.count("\n") - crlf else "\n"
    return text.replace("\r\n", "\n"), newline, bom


def encode_text_file(text: str, newline: str, bom: bool) -> bytes:
    """Encode ``text`` back with its original newline convention and optional BOM."""
    if newline == "\r\n":
        text = text.replace("\n", "\r\n")
    data = text.encode("utf-8")
    return (b"\xef\xbb\xbf" + data) if bom else data
