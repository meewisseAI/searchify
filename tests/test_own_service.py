"""The own service: four addresses, and what must never run here is locked off."""
import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import sys  # noqa: E402

from searchify import own_service, service  # noqa: E402
from searchify.extract import reader  # noqa: E402
from searchify.search import SearchBackendError  # noqa: E402

search = sys.modules["searchify.search"]  # the module; `searchify.search` is also a function

own = TestClient(own_service.app)
sami = TestClient(service.app)
URL = "https://a.example/"


def test_only_the_four_addresses_exist():
    paths = {(m, r.path) for r in own_service.app.routes for m in getattr(r, "methods", ()) if m != "HEAD"}
    assert paths == {("GET", "/health"), ("POST", "/search"), ("POST", "/extract"),
                     ("POST", "/capture"), ("GET", "/openapi.json")}
    assert own.post("/passages", json={"query": "q"}).status_code == 404
    assert own.get("/docs").status_code == 404


# --- lock: no paid page reader -------------------------------------------------------

@pytest.fixture
def a_page_that_fails(monkeypatch):
    """Every page fails in the own stages, a Tavily key is set, and calls to Tavily are counted."""
    calls = []
    monkeypatch.setenv("TAVILY_API_KEY", "test-key-not-real")
    monkeypatch.setattr(reader.pages_mod, "read_pages",
                        lambda urls, *a, **k: ([], [{"url": u, "error": "HTTP 403", "reason": "blocked"} for u in urls]))
    monkeypatch.setattr(reader.render_mod, "enabled", lambda: False)
    monkeypatch.setattr(reader.stealth_mod, "enabled", lambda: False)
    monkeypatch.setattr(reader, "tavily_post", lambda *a, **k: calls.append(a) or {"results": []})
    return calls


def test_a_failed_page_never_goes_to_tavily(a_page_that_fails):
    for body in ({"urls": [URL]}, {"urls": [URL], "cloud_fallback": True}):
        out = own.post("/extract", json=body).json()
        assert out["results"] == [] and out["failed"][0]["url"] == URL
    assert a_page_that_fails == []


def test_the_same_page_does_go_to_tavily_in_the_unlocked_service(a_page_that_fails):
    sami.post("/extract", json={"urls": [URL]})
    assert len(a_page_that_fails) == 1  # so the test above really tests the lock


# --- lock: no disguised browser ------------------------------------------------------

@pytest.fixture
def a_page_only_the_disguised_browser_reads(monkeypatch):
    calls = []
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setattr(reader.pages_mod, "read_pages",
                        lambda urls, *a, **k: ([], [{"url": u, "error": "HTTP 403", "reason": "blocked"} for u in urls]))
    monkeypatch.setattr(reader.render_mod, "enabled", lambda: True)
    monkeypatch.setattr(reader.render_mod, "try_render", lambda url, timeout: ("tried", None))
    monkeypatch.setattr(reader.render_mod, "try_render_direct", lambda url, timeout: ("tried", None))
    monkeypatch.setattr(reader.stealth_mod, "enabled", lambda: True)
    monkeypatch.setattr(reader.stealth_mod, "try_stealth", lambda url, timeout: calls.append(url) or ("tried", None))
    return calls


def test_the_disguised_browser_never_starts(a_page_only_the_disguised_browser_reads):
    for body in ({"urls": [URL]}, {"urls": [URL], "max_stage": "stealth"}):
        assert own.post("/extract", json=body).json()["failed"][0]["url"] == URL
    assert a_page_only_the_disguised_browser_reads == []


def test_it_does_start_in_the_unlocked_service(a_page_only_the_disguised_browser_reads):
    sami.post("/extract", json={"urls": [URL]})
    assert a_page_only_the_disguised_browser_reads == [URL]


@pytest.mark.parametrize("wish, stage", [(None, "browser"), ("stealth", "browser"), ("browser", "browser"),
                                         ("tls", "tls"), ("plain", "plain")])
def test_a_request_may_ask_for_less_but_never_for_more(monkeypatch, wish, stage):
    seen = {}
    monkeypatch.setattr(own_service, "read_pages_ex", lambda urls, fmt, **kw: seen.update(kw) or ([], [], {}))
    own.post("/extract", json={"urls": [URL], **({"max_stage": wish} if wish else {})})
    assert seen["max_stage"] == stage and seen["cloud_fallback"] is False


# --- lock: only the keyless search ---------------------------------------------------

@pytest.fixture
def every_search_backend(monkeypatch):
    """The keyless search fails, the others are set up and would answer; calls are noted."""
    asked = []

    def backend(name, hits):
        def run(query, max_results, **kw):
            asked.append(name)
            if hits is None:
                raise SearchBackendError("rate_limited: no")
            return hits
        return run
    monkeypatch.setenv("SERPER_API_KEY", "test-key-not-real")
    monkeypatch.setenv("TAVILY_API_KEY", "test-key-not-real")
    monkeypatch.setenv("SEARXNG_URL", "http://searx.example")
    hit = [{"title": "T", "url": "https://paid.example/", "content": "c", "engine": "x"}]
    monkeypatch.setattr(search, "BACKENDS", {"duckduckgo": backend("duckduckgo", None), "searxng": backend("searxng", hit),
                                             "serper": backend("serper", hit), "tavily": backend("tavily", hit)})
    return asked


@pytest.mark.parametrize("wish", [None, "searxng", "serper", "tavily"])
def test_search_asks_only_the_keyless_search(every_search_backend, wish):
    out = own.post("/search", json={"query": "q", **({"backend": wish} if wish else {})}).json()
    assert every_search_backend == ["duckduckgo"]
    assert out["results"] == [] and out["status"] == {"reason": "rate_limited", "engine": "duckduckgo"}


def test_the_unlocked_service_does_go_on_to_the_others(every_search_backend):
    out = sami.post("/search", json={"query": "q"}).json()
    assert every_search_backend[0] == "duckduckgo" and len(every_search_backend) > 1
    assert out["results"][0]["url"] == "https://paid.example/"


# --- what stays as it was ------------------------------------------------------------

def test_search_passes_the_request_on_and_answers_in_sami_s_shape(monkeypatch):
    seen = {}

    def report(query, max_results, **kw):
        seen.update(kw, query=query, max_results=max_results)
        return {"results": [{"title": "T", "url": "https://a.example/", "content": "c", "engine": "duckduckgo"}],
                "error": None, "backend": "duckduckgo"}
    monkeypatch.setattr(service, "search_report", report)
    out = own.post("/search", json={"query": "q", "max_results": 3, "language": "nl", "country": "be",
                                    "time_range": "week", "include_domains": ["a.example"]}).json()
    assert seen == {"query": "q", "max_results": 3, "backend": "duckduckgo", "language": "nl", "country": "be",
                    "time_range": "week", "include_domains": ["a.example"]}
    assert out == {"results": [{"title": "T", "url": "https://a.example/", "content": "c", "engine": "duckduckgo"}],
                   "error": None, "backend": "duckduckgo"}


def test_extract_passes_the_request_on(monkeypatch):
    seen = {}
    doc = {"url": URL, "title": "T", "content": "text"}
    monkeypatch.setattr(own_service, "read_pages_ex",
                        lambda urls, fmt, **kw: seen.update(kw, urls=urls, fmt=fmt) or ([doc], [], {}))
    out = own.post("/extract", json={"urls": [URL], "fmt": "markdown", "structured": True, "detail": True,
                                     "cloud_fallback": False, "full_text": True, "budget": "low"}).json()
    assert seen == {"urls": [URL], "fmt": "markdown", "structured": True, "full_text": True,
                    "max_stage": "browser", "cloud_fallback": False, "budget": "low"}
    assert out == {"results": [doc], "failed": []}


def test_limits_on_the_request_still_hold():
    assert own.post("/extract", json={"urls": [URL] * 51}).status_code == 422
    assert own.post("/search", json={"query": "x" * 2001}).status_code == 422
    assert own.post("/extract", json={"urls": [URL], "max_stage": "rocket"}).status_code == 422
