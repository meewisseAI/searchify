"""Playwright's own Chromium first, then the installed Chrome, and a clear word when neither starts."""
import asyncio
from types import SimpleNamespace

import pytest

from searchify.extract import render

GONE = RuntimeError("BrowserType.launch: Executable doesn't exist at /x")


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(render, "_missing", False)


def _pw(own, chrome=None):
    calls = []

    async def launch(**options):
        calls.append(options)
        answer = chrome if options.get("channel") == "chrome" else own
        if isinstance(answer, Exception):
            raise answer
        return answer

    return SimpleNamespace(chromium=SimpleNamespace(launch=launch)), calls


def test_own_chromium_is_used_when_present():
    pw, calls = _pw("own")
    assert asyncio.run(render._launch(pw)) == "own" and len(calls) == 1


def test_chrome_steps_in_with_the_same_safety_settings():
    pw, calls = _pw(GONE, "chrome")
    assert asyncio.run(render._launch(pw)) == "chrome"
    assert calls[1] == {**calls[0], "channel": "chrome"} and calls[1]["proxy"] == render._DEAD_PROXY
    assert not render.browser_missing()


def test_no_browser_at_all_is_said():
    pw, _ = _pw(GONE, RuntimeError("Chromium distribution 'chrome' is not found"))
    with pytest.raises(RuntimeError):
        asyncio.run(render._launch(pw))
    assert render.browser_missing()


def test_another_start_error_does_not_switch_browsers():
    pw, calls = _pw(RuntimeError("crashed"), "chrome")
    with pytest.raises(RuntimeError):
        asyncio.run(render._launch(pw))
    assert len(calls) == 1 and not render.browser_missing()


def test_the_service_says_the_browser_is_missing(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from searchify import own_service as service

    monkeypatch.setattr(service, "read_pages_ex", lambda *a, **k: ([], [{"url": "https://a.example/", "error": "x"}], {}))
    client = TestClient(service.app)
    ask = {"urls": ["https://a.example/"]}
    assert client.get("/health").json() == {"status": "ok"}
    assert "browser" not in client.post("/extract", json=ask).json()["status"]
    monkeypatch.setattr(render, "_missing", True)
    assert client.get("/health").json() == {"status": "ok", "browser": "missing"}
    assert client.post("/extract", json=ask).json()["status"]["browser"] == "missing"


def test_health_starts_the_browser_only_when_asked(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from searchify import own_service as service

    asked = []
    answer = {"starts": True}
    monkeypatch.setattr(render, "browser_starts", lambda: asked.append(1) or answer["starts"])
    client = TestClient(service.app)
    assert client.get("/health").json() == {"status": "ok"} and not asked
    assert client.get("/health?browser=1").json() == {"status": "ok", "browser": "ok"}
    answer["starts"] = False
    assert client.get("/health?browser=1").json() == {"status": "ok", "browser": "failed"}
    monkeypatch.setattr(render, "_missing", True)
    assert client.get("/health?browser=1").json() == {"status": "ok", "browser": "missing"}
    answer["starts"] = None
    assert client.get("/health?browser=1").json() == {"status": "ok", "browser": "off"}


def test_browser_starts_is_none_when_switched_off_and_false_when_the_start_fails(monkeypatch):
    monkeypatch.setenv("READER_RENDER", "0")
    assert render.browser_starts() is None
    monkeypatch.setattr(render, "enabled", lambda: True)

    async def broken():
        raise RuntimeError("crashed")

    monkeypatch.setattr(render._ENGINE, "shared_browser", broken)
    assert render.browser_starts(timeout=2) is False
