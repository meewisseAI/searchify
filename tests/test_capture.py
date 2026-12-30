"""POST /capture: the address blocks (pure), the limits, and a whole visit in a real browser
on a made-up shop finder that is answered from this file, without network."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from searchify import own_service as service
from searchify.extract import capture as capture_mod
from searchify.extract import render
from searchify.extract.cards import cards

client = TestClient(service.app)

SHOP = '<li class="shop"{}><h3 class="shop-name"><b>{}</b> <i>Store</i></h3><span>Laan 1</span><span>1234 AB Erp</span><a href="tel:010">call</a><a class="btn" href="/x">more</a></li>'


def test_repeated_blocks_with_an_address_are_found():
    html = "<nav>" + '<li class="m">Menu 2026</li>' * 9 + "</nav><ul>" + "".join(SHOP.format("", n) for n in "ABC") + "</ul>"
    got = cards(html)
    assert [c["name"] for c in got] == ["A Store", "B Store", "C Store"]
    assert got[0]["lines"][-4:] == ["Laan 1", "1234 AB Erp", "call", "more"] and got[0]["links"] == ["tel:010"]


def test_blocks_inside_a_script_and_positions_on_the_block():
    script = "".join("add({content: '" + SHOP.format(' data-lat=\\"52.1\\" data-lng=\\"5.2\\"', n).replace("</", "<\\/") + "'});" for n in "ABC")
    got = cards(script)
    assert len(got) == 3 and (got[0]["lat"], got[0]["lng"]) == (52.1, 5.2)


@pytest.mark.parametrize("html", ["", "   ", "<p>x</p>", '<li class="a">Laan 1, 1234 AB Erp</li>', '<li class="a">Saw 3</li>' * 9])
def test_a_page_without_such_a_list_gives_nothing(html):
    assert cards(html) == []


def test_one_or_two_shops_count_only_outside_header_and_footer():
    one = SHOP.format("", "A")
    assert [c["name"] for c in cards("<main><ul>" + one + "</ul></main>")] == ["A Store"]
    assert cards("<main><p>x</p></main><footer><ul>" + one + "</ul></footer>") == []


def test_postcode_and_town_in_separate_elements():
    html = "".join(f'<div class="d"><p>S{n}</p><p>Laan 1</p><p>1234 AB</p><p>Erp</p></div>' for n in "ABC")
    assert len(cards(html)) == 3


def test_a_page_built_to_be_slow_is_cut_off():
    html = "".join(f'<div class="c{i // 3}">' for i in range(6000)) + "1234 AB Erp" + "</div>" * 6000
    t = time.monotonic()
    cards(html)
    assert time.monotonic() - t < 8


@pytest.mark.parametrize("text,more", [("Toon meer", True), ("Load more", True), ("Meer winkels", True), ("Meer info", False),
                                       ("Meer informatie", False), ("More details", False)])
def test_only_buttons_that_add_to_the_list_are_more(text, more):
    assert bool(capture_mod._MORE.search(text)) is more


def test_json_in_a_string_with_html_stays_json():
    assert capture_mod._is_json(json.dumps(json.dumps([{"name": "<b>x</b>"}]))) and not capture_mod._is_json("<p>x</p>")


def test_limits_and_refused_addresses(monkeypatch):
    assert client.post("/capture", json={"url": "https://a.example", "searches": ["x"] * 9}).status_code == 422
    monkeypatch.setattr(render, "direct_enabled", lambda: True)
    assert client.post("/capture", json={"url": "http://127.0.0.1/"}).json()["error"] == "address_blocked"
    monkeypatch.setattr(render, "direct_enabled", lambda: False)
    assert client.post("/capture", json={"url": "https://a.example"}).json()["error"] == "browser_off"


PAGE = """<html><body><div id=c><button onclick="hit('accepted')">Alles accepteren</button><button onclick="hit('refused');c.remove()">Weigeren</button></div>
<header><input type=search placeholder="Search products"></header><form class="dealer-form" onsubmit="go();return false"><input placeholder="Postcode of plaats"><button>Zoek</button></form>
<ul id=l></ul><script>const hit = x => fetch('/hit/' + x);
async function go() { const q = document.querySelector('form input').value; const r = await (await fetch('/api?q=' + q)).json(); l.innerHTML = r.html; }</script></body></html>"""


def test_a_visit_refuses_cookies_searches_and_records(monkeypatch):
    seen = []

    async def site(route):
        url = route.request.url
        seen.append(url)
        if "/api" in url:
            await route.fulfill(content_type="application/json", body=json.dumps({"html": "".join(SHOP.format("", n) for n in "ABC")}))
        elif "/hit/" in url:
            await route.fulfill(content_type="application/json", body="{}")
        else:
            await route.fulfill(content_type="text/html", body=PAGE)

    monkeypatch.setattr(render, "direct_enabled", lambda: True)
    monkeypatch.setattr(render, "url_allowed", lambda u: True)
    monkeypatch.setattr(render, "_skip_heavy", site)
    got = capture_mod.capture("https://finder.example/", ["1234 AB", "Erp"], "NL")
    if got.get("error") == "browser_missing":
        pytest.skip("no browser on this machine")
    assert "error" not in got and got["field"] == "Postcode of plaats" and got["searches"] == ["1234 AB", "Erp"]
    assert any("refused" in u for u in seen) and not any("accepted" in u for u in seen)
    assert [r["after"] for r in got["responses"] if "/api" in r["url"]] == ["1234 AB", "Erp"]
    assert len(got["pages"][-1]["cards"]) == 3 and got["pages"][0]["after"] is None
