from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fixture_text(name: str, encoding: str = "windows-1254") -> str:
    return fixture_bytes(name).decode(encoding)


@pytest.fixture
def anyio_backend():
    return "asyncio"
