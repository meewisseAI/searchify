"""full_text: the whole page, opt-in; the main text and the cached document stay as they were."""
import pytest
from lxml import html

from searchify.extract import pages, reader
from searchify.extract.fulltext import full_text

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

    from searchify import service

    client = TestClient(service.app)
    ask = {"urls": ["https://a.example/"]}
    assert "full_text" not in client.post("/extract", json=ask).json()["results"][0]
    assert client.post("/extract", json={**ask, "full_text": True}).json()["results"][0]["full_text"] == doc["full_text"]
