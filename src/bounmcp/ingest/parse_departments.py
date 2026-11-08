"""Parse /scripts/ectsdepsel.asp: the (short_name, department name) pairs sch.asp accepts."""

from __future__ import annotations

import html
import re

from bounmcp.models import Department

_LINK = re.compile(r'href="/scripts/ects\.asp\?bolum=([A-Z]+)">\s*<font[^>]*>([^<]*)</font>')


def parse_departments(text: str) -> list[Department]:
    """Return every link as a pair; short_name values repeat, so the pair is the key."""
    return [
        Department(short_name=code, name=html.unescape(name).strip())
        for code, name in _LINK.findall(text)
    ]
