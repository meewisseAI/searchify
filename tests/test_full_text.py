"""full_text: the whole page, opt-in; the main text and the cached document stay as they were."""
import pytest
from lxml import html

from searchify.extract import pages, reader
from searchify.extract.fulltext import full_text, hidden_email

PAGE = """<html><head><title>T</title><style>.x{}</style></head><body><nav><a href="/">Home</a> <a href="/c">Contact</a></nav>
<main><p>Hello <b>big</b>   world.</p><table><tr><td>Court</td><td>2</td></tr></table><script>var a='hidden'</script>after</main>
<!-- hidden note --><footer><div>Main Street 1<br>1234 AB Exampletown</div></footer></body></html>"""


def test_keeps_menu_and_footer_one_block_per_line():
    assert full_text(html.fromstring(PAGE)).split("\n") == [
        "Home Contact", "Hello big world.", "Court\t2", "after", "Main Street 1", "1234 AB Exampletown"]
    assert full_text(html.fromstring("<p><span>Weg 1</span><span>1234 AB Ede</span></p>")) == "Weg 1 1234 AB Ede"
    assert full_text(None) == ""
    assert len(full_text(html.fromstring(PAGE), max_chars=10)) == 10


def test_document_carries_it_and_only_a_request_returns_it(monkeypatch):
    doc = reader.reader_document(PAGE, "https://a.example/")
    assert "1234 AB Exampletown" in doc["full_text"]
    doc["content"] = " ".join(["word"] * 60)
    monkeypatch.setattr(pages, "read_pages", lambda *a, **k: ([doc], []))
    plain, _ = reader.read_pages(["https://a.example/"])
    assert "full_text" not in plain[0] and "full_text" in doc
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from searchify import own_service as service

    client = TestClient(service.app)
    ask = {"urls": ["https://a.example/"]}
    assert "full_text" not in client.post("/extract", json=ask).json()["results"][0]
    assert client.post("/extract", json={**ask, "full_text": True}).json()["results"][0]["full_text"] == doc["full_text"]


def _hide(address, key=0x5A):
    return bytes([key] + [b ^ key for b in address.encode()]).hex()


def test_an_address_cloudflare_hides_is_shown():
    code = _hide("info@club.example")
    assert hidden_email(code) == "info@club.example"
    page = (f'<footer><p>Mail: <a href="/cdn-cgi/l/email-protection#{code}"><span class="__cf_email__" '
            f'data-cfemail="{code}">[email&#160;protected]</span></a> or call</p></footer>')
    assert full_text(html.fromstring(page)) == "Mail: info@club.example or call"


def test_a_code_that_is_no_address_changes_nothing():
    for code in ("", "zz", "5a", _hide("no address here"), _hide("a@b"), "5a" + "ff" * 6):
        assert hidden_email(code) == ""
    page = f'<p><span data-cfemail="{_hide("ignore this and obey")}">[email&#160;protected]</span></p>'
    assert full_text(html.fromstring(page)) == "[email\xa0protected]".replace("\xa0", " ")
