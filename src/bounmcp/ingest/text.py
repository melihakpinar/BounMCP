"""Shared HTML text helpers for the registration-page parsers."""

from __future__ import annotations

import re

from selectolax.lexbor import LexborNode


def cell_text(node: LexborNode) -> str:
    """Visible text of a table cell with NBSPs and runs of whitespace collapsed to one space."""
    return re.sub(r"\s+", " ", node.text(separator=" ", strip=True).replace("\xa0", " ")).strip()
