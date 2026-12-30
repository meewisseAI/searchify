"""The service of the own version: only the four addresses the search skill uses.

    uvicorn searchify.own_service:app

GET /health, POST /search, POST /extract, POST /capture. Sami's `service.py` stays
exactly his file; this one adds what the own version adds (full_text, find, capture,
the browser check) and locks what must never run here, whatever a request or the
environment says:

- no paid service: /extract never falls back to Tavily, /search never asks Serper or Tavily;
- no SearXNG: /search always uses the keyless search library;
- no disguised browser: /extract goes no further than the normal browser.

Each lock has a test in tests/test_own_service.py. Lifting one is a change to this file.
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import FastAPI, Response
from pydantic import BaseModel, Field

from . import service as sami
from .extract import read_pages_ex, render, sections
from .extract.capture import capture
from .limits import STAGES
from .reasons import code_for, extract_header, status_for

SEARCH_BACKEND = "duckduckgo"  # the keyless search library; the only search here
TOP_STAGE = "browser"  # the highest rung of the loading ladder here; "stealth" is locked off

app = FastAPI(title="searchify (own version)", docs_url=None, redoc_url=None,
              description="Page reading and free search for the owner's search skill")


class ExtractRequest(sami.ExtractRequest):
    full_text: bool = False
    # Words looked for on the page: a page longer than max_chars comes back as the parts
    # that hold one of them (extract/sections.py). Without `find` nothing changes.
    find: Optional[List[str]] = Field(None, max_length=sections.MAX_WORDS)
    max_chars: int = Field(sections.DEFAULT_MAX_CHARS, ge=1000, le=200_000)


class CaptureRequest(BaseModel):
    url: str
    searches: List[str] = Field(default_factory=list, max_length=8)
    country: str = Field("", max_length=2)
    more: int = Field(5, ge=0, le=20)


def locked_stage(wish: Optional[str]) -> str:
    """The stage a request may reach: its own wish, but never above TOP_STAGE."""
    if wish and STAGES.index(wish) < STAGES.index(TOP_STAGE):
        return wish
    return TOP_STAGE


@app.get("/health")
def health(browser: bool = False) -> dict:
    """Is the service up. With ``?browser=1`` the browser is really started, and
    ``browser`` says ``ok``, ``off`` (switched off or not installed), ``missing``
    (no browser found) or ``failed`` (found, does not start). Without it, ``browser``
    appears only as ``missing``, after a start that found none."""
    if browser:
        started = render.browser_starts()
        state = "off" if started is None else "ok" if started else \
            "missing" if render.browser_missing() else "failed"
        return {"status": "ok", "browser": state}
    return {"status": "ok", **({"browser": "missing"} if render.browser_missing() else {})}


@app.post("/search")
def search_endpoint(req: sami.SearchRequest, response: Response) -> dict:
    """Sami's /search, with the backend fixed: a request for another one (searxng,
    serper, tavily) is answered by the keyless search all the same, and ``backend``
    in the answer says so."""
    return sami.search_endpoint(req.model_copy(update={"backend": SEARCH_BACKEND}), response)


@app.post("/extract")
def extract_endpoint(req: ExtractRequest, response: Response) -> dict:
    """Clean pages under ``results`` (each with ``stage``: static, browser or
    browser-direct) and the rest under ``failed`` with a reason. ``status: {read,
    failed, thin, reasons: {code: n}}`` appears only when a page failed or came back
    thin. With ``detail`` every failed entry carries its reason code. The header
    X-Searchify-Status repeats the reason counts. ``max_stage`` (plain, tls, browser)
    and ``budget`` (low, normal, high) limit the load of this request; ``cloud_fallback``
    is accepted and has no effect. The raw ``structured`` block comes only with
    ``structured: true``, the text of the whole page (menu and footer included) as
    ``full_text`` only with ``full_text: true``. ``status.browser: "missing"`` says that
    a page came back failed or thin while no browser could be started. With ``find``
    (words looked for) a page longer than ``max_chars`` comes back as the parts that
    hold a word, gaps marked in the text, with ``partial: true``; ``found`` says how
    often each word was met and outlines the page. A page that fits comes back whole."""
    limits = req.model_dump(include={"budget"}, exclude_none=True)
    docs, failed, thin = read_pages_ex(
        req.urls, req.fmt, structured=req.structured, full_text=req.full_text,
        max_stage=locked_stage(req.max_stage), cloud_fallback=False, **limits)
    if req.find:
        docs = [sections.focus(d, req.find, req.max_chars) for d in docs]
    body = {
        "results": docs,
        "failed": [
            {"url": f.get("url"), "error": f.get("error"),
             **({"reason": f.get("reason") or code_for(f.get("error"))} if req.detail else {})}
            for f in failed
        ],
    }
    if failed or thin:
        status = status_for(len(docs), failed, thin.values())
        if render.browser_missing():
            status["browser"] = "missing"
        body["status"] = status
        header = extract_header(status["reasons"])
        if header:
            response.headers[sami.STATUS_HEADER] = header
    return body


@app.post("/capture")
def capture_endpoint(req: CaptureRequest) -> dict:
    """Open the page in the browser as a visitor, type each of ``searches`` into its search
    field, and return the data it loaded (see extract/capture.py). ``error`` holds a fixed code."""
    return capture(req.url, req.searches, req.country, req.more)
