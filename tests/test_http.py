import httpx
import pytest

from bounmcp.ingest.http import (
    Blocked,
    RegClient,
    prereq_params,
    quota_params,
    sch_params,
    split_course_code,
)


def _client(tmp_path, handler, **kw):
    return RegClient(tmp_path, transport=httpx.MockTransport(handler), sleep=lambda s: None, **kw)


def test_get_asp_decodes_cp1254_and_snapshots(tmp_path):
    body = "TURİZM".encode("windows-1254")
    c = _client(tmp_path, lambda req: httpx.Response(200, content=body))
    assert c.get_asp("/scripts/ectsdepsel.asp", {}, key="deps") == "TURİZM"
    assert (tmp_path / "deps.html").read_bytes() == body


def test_get_asp_sends_user_agent_and_params(tmp_path):
    seen = {}

    def handler(req):
        seen["ua"] = req.headers["user-agent"]
        seen["url"] = str(req.url)
        return httpx.Response(200, content=b"ok")

    _client(tmp_path, handler).get_asp("/scripts/sch.asp", {"donem": "2026/2027-1", "kisaadi": "CMPE"}, key="k")
    assert seen["ua"].startswith("BounMCP/")
    assert seen["url"].startswith("https://registration.bogazici.edu.tr/scripts/sch.asp?donem=")


def test_blocked_raises(tmp_path):
    c = _client(tmp_path, lambda req: httpx.Response(200, content=b"<html><title>Alert</title></html>"))
    with pytest.raises(Blocked):
        c.get_asp("/x", {}, key="k")


def test_pacing_sleeps_between_requests(tmp_path):
    slept = []
    c = RegClient(
        tmp_path,
        min_interval=1.0,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"ok")),
        sleep=slept.append,
    )
    c.get_asp("/a", {}, key="a")
    c.get_asp("/b", {}, key="b")
    assert len(slept) == 1 and 0 < slept[0] <= 1.0


def test_server_error_is_retried_then_succeeds(tmp_path):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(500) if calls["n"] < 3 else httpx.Response(200, content=b"ok")

    assert _client(tmp_path, handler).get_asp("/a", {}, key="a") == "ok"
    assert calls["n"] == 3


def test_client_error_is_not_retried(tmp_path):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(404)

    with pytest.raises(httpx.HTTPStatusError):
        _client(tmp_path, handler).get_asp("/a", {}, key="a")
    assert calls["n"] == 1


def test_get_json_404_returns_none(tmp_path):
    c = _client(tmp_path, lambda req: httpx.Response(404, json={"title": "Not Found"}))
    assert c.get_json("/backend/api/dersler/ZZ/ozet", None, key="z") is None


def test_get_json_parses_and_snapshots(tmp_path):
    c = _client(tmp_path, lambda req: httpx.Response(200, json={"a": 1}))
    assert c.get_json("/backend/api/x", {"page": "1"}, key="x") == {"a": 1}
    assert (tmp_path / "x.json").exists()


def test_split_course_code():
    assert split_course_code("CMPE362") == ("CMPE", "362")
    assert split_course_code("EE212") == ("EE", "212")
    assert split_course_code("SWE59B") == ("SWE", "59B")
    with pytest.raises(ValueError):
        split_course_code("X1")


def test_param_builders():
    assert sch_params("2026/2027-1", "CMPE", "COMPUTER ENGINEERING") == {
        "donem": "2026/2027-1", "kisaadi": "CMPE", "bolum": "COMPUTER ENGINEERING"}
    assert quota_params("CMPE", "362", "01", "2026/2027-1") == {
        "abbr": "CMPE", "code": "362", "section": "01", "donem": "2026/2027-1"}
    assert prereq_params("MATH", "202") == {"abbr": "MATH", "code": "202"}
