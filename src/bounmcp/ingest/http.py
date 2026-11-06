"""Polite HTTP client for registration.bogazici.edu.tr.

- one request per second (monotonic clock, injectable sleep for tests)
- every raw response is written to a snapshot directory so parsers can be re-run offline
- ASP pages are decoded as windows-1254 (the server declares no usable charset)
- the "Alert" / reCAPTCHA page aborts the run instead of being retried
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from tenacity import (
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

BASE = "https://registration.bogazici.edu.tr"
UA = "BounMCP/0.1 (CMPE492 graduation project)"
ASP_ENCODING = "windows-1254"

_BLOCK_MARKERS = ("<title>Alert</title>", "You could not pass the reCAPTCHA check")
_COURSE_CODE = re.compile(r"^([A-Z]{2,4})([A-Z0-9]{3})$")


class Blocked(Exception):
    """The server answered with its block page; stop the whole run."""


class Transient(Exception):
    """Network error or 5xx; safe to retry."""


def split_course_code(code: str) -> tuple[str, str]:
    """'CMPE362' -> ('CMPE', '362'); 'SWE59B' -> ('SWE', '59B')."""
    m = _COURSE_CODE.match(code)
    if m is None:
        raise ValueError(f"not a course code: {code!r}")
    return m.group(1), m.group(2)


def sch_params(term: str, kisaadi: str, bolum: str) -> dict[str, str]:
    return {"donem": term, "kisaadi": kisaadi, "bolum": bolum}


def quota_params(abbr: str, code: str, section: str, term: str) -> dict[str, str]:
    return {"abbr": abbr, "code": code, "section": section, "donem": term}


def prereq_params(abbr: str, code: str) -> dict[str, str]:
    return {"abbr": abbr, "code": code}


class RegClient:
    def __init__(
        self,
        snapshot_dir: Path,
        min_interval: float = 1.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._http = httpx.Client(
            base_url=BASE,
            headers={"User-Agent": UA},
            timeout=httpx.Timeout(30.0, connect=10.0),
            transport=transport,
        )
        self.snapshot_dir = Path(snapshot_dir)
        self.min_interval = min_interval
        self._sleep = sleep
        self._last = 0.0

    def close(self) -> None:
        self._http.close()

    def _pace(self) -> None:
        wait = self._last + self.min_interval - time.monotonic()
        if self._last and wait > 0:
            self._sleep(wait)
        self._last = time.monotonic()

    def _get(self, path: str, params: dict[str, str] | None, accept: str) -> httpx.Response:
        retrying = Retrying(
            stop=stop_after_attempt(4),
            wait=wait_exponential_jitter(multiplier=2, max=60),
            retry=retry_if_exception_type(Transient),
            reraise=True,
            sleep=self._sleep,
        )
        return retrying(self._get_once, path, params, accept)

    def _get_once(self, path: str, params: dict[str, str] | None, accept: str) -> httpx.Response:
        self._pace()
        try:
            r = self._http.get(path, params=params, headers={"Accept": accept})
        except (httpx.TransportError, httpx.TimeoutException) as e:
            raise Transient(str(e)) from e
        if r.status_code >= 500:
            raise Transient(f"HTTP {r.status_code} for {path}")
        return r

    def _snapshot(self, key: str, suffix: str, content: bytes) -> None:
        p = self.snapshot_dir / f"{key}{suffix}"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)

    def get_asp(self, path: str, params: dict[str, str], key: str) -> str:
        r = self._get(path, params, accept="text/html")
        r.raise_for_status()
        text = r.content.decode(ASP_ENCODING)
        if any(marker in text for marker in _BLOCK_MARKERS):
            raise Blocked(f"block page returned for {path}")
        self._snapshot(key, ".html", r.content)
        return text

    def get_json(self, path: str, params: dict[str, str] | None, key: str) -> Any:
        r = self._get(path, params, accept="application/json")
        if r.status_code == 404:
            return None
        r.raise_for_status()
        data = r.json()
        self._snapshot(key, ".json", json.dumps(data, ensure_ascii=False).encode("utf-8"))
        return data
