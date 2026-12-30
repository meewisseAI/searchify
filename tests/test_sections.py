"""Find on a page: a long page comes back as the parts that hold the words, marked as partial."""
import pytest

from searchify.extract import sections

FILL = "Nothing of interest stands in this paragraph, it only makes the page long."


def _page(paragraphs: int = 300) -> str:
    parts = ["# Shop", "## About us"] + [f"{FILL} ({i})" for i in range(paragraphs)]
    parts += ["## Prices", "The scope costs € 4.909,95 per piece.", "Shipping is free.",
              "### Stock", "Not enough in stock today."]
    parts += ["## History"] + [f"{FILL} ({i})" for i in range(paragraphs)]
    return "\n\n".join(parts)


def test_a_page_that_fits_comes_back_whole():
    text, found, partial = sections.find_in_text("# T\n\nThe Price is 5.", ["price", "stock"], 1000)
    assert text == "# T\n\nThe Price is 5." and partial is False
    assert found["matches"] == {"price": 1, "stock": 0}


def test_a_long_page_gives_the_parts_with_the_words_under_their_headings():
    page = _page()
    text, found, partial = sections.find_in_text(page, ["€", "stock"], 2000)
    assert partial is True and len(text) < 2000
    assert "The scope costs € 4.909,95 per piece." in text
    assert "Not enough in stock today." in text
    assert "## Prices" in text and "### Stock" in text and "# Shop" in text
    assert "## History" not in text
    assert found["matches"] == {"€": 1, "stock": 2}  # the heading Stock counts too
    assert found["chars_total"] == len(page) and found["parts_matched"] == 3


def test_every_gap_is_marked_with_its_size():
    page = _page()
    text, _, _ = sections.find_in_text(page, ["€"], 2000)
    gaps = [int(g.replace(",", "")) for g in
            __import__("re").findall(r"\[\.\.\. ([\d,]+) characters not shown \.\.\.\]", text)]
    assert len(gaps) == 2
    shown = len(text) - sum(len(f"\n\n[... {g:,} characters not shown ...]\n\n") for g in gaps)
    assert abs(shown + sum(gaps) - len(page)) < 20  # shown and left out add up to the page


def test_no_word_on_a_long_page_gives_no_text_and_says_so():
    text, found, partial = sections.find_in_text(_page(), ["warranty"], 2000)
    assert partial is True and "characters not shown" in text and FILL not in text
    assert found["matches"] == {"warranty": 0} and found["parts_shown"] == 0
    assert [h["title"] for h in found["outline"]] == ["Shop", "About us", "Prices", "Stock", "History"]


def test_the_outline_says_where_the_matches_are():
    _, found, _ = sections.find_in_text(_page(), ["€", "stock"], 2000)
    by_title = {h["title"]: h for h in found["outline"]}
    assert by_title["Prices"]["matches"] == 1 and by_title["Stock"]["matches"] == 2
    assert by_title["History"]["matches"] == 0 and by_title["History"]["chars"] > 10_000


def test_case_and_accents_do_not_matter():
    page = _page() + "\n\nOns Café is open."
    text, found, _ = sections.find_in_text(page, ["CAFE"], 2000)
    assert "Ons Café is open." in text and found["matches"] == {"cafe": 1}


def test_a_long_table_gives_the_rows_with_the_word_and_its_header():
    rows = ["| Shop | Price |", "|---|---|"] + [f"| Shop {i} | € {i},00 |" for i in range(400)]
    page = "# Offers\n\n" + "\n".join(rows)
    text, _, partial = sections.find_in_text(page, ["Shop 250 "], 1500)
    assert partial is True
    assert "| Shop | Price |\n|---|---|" in text and "| Shop 250 | € 250,00 |" in text
    assert "| Shop 100 |" not in text


def test_more_matches_than_fit_shows_the_parts_with_most_words_first():
    paragraphs = [f"The price of item {i} is unknown." for i in range(400)]
    paragraphs[350] = "The price of the scope is € 10 and it is in stock."
    text, found, _ = sections.find_in_text("\n\n".join(paragraphs), ["price", "€", "stock"], 1500)
    assert "in stock" in text and len(text) < 2500
    assert found["parts_matched"] == 400 and found["parts_shown"] < 400


def test_one_very_long_line_is_taken_in_pieces():
    line = " ".join(["word"] * 5000) + " the answer is 42 " + " ".join(["word"] * 5000)
    text, _, partial = sections.find_in_text(line, ["answer"], 3000)
    assert partial is True and "the answer is 42" in text and len(text) < 3000


def test_focus_leaves_the_document_alone_and_marks_the_copy():
    doc = {"url": "https://a.example/", "content": _page()}
    out = sections.focus(doc, ["€"], 2000)
    assert out is not doc and doc["content"] == _page() and "found" not in doc
    assert out["partial"] is True and "€ 4.909,95" in out["content"]
    assert sections.focus(doc, [], 2000) is doc and sections.focus(doc, ["  "], 2000) is doc


def test_the_extract_address_takes_find_and_changes_nothing_without_it(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from searchify import own_service as service

    doc = {"url": "https://a.example/", "title": "T", "content": _page()}
    monkeypatch.setattr(service, "read_pages_ex", lambda urls, fmt, **kw: ([doc], [], {}))
    client = TestClient(service.app)
    plain = client.post("/extract", json={"urls": ["https://a.example/"]}).json()
    assert plain == {"results": [doc], "failed": []}
    got = client.post("/extract", json={"urls": ["https://a.example/"], "find": ["€"],
                                        "max_chars": 2000}).json()["results"][0]
    assert got["partial"] is True and "€ 4.909,95" in got["content"] and len(got["content"]) < 2000
    assert got["found"]["chars_total"] == len(doc["content"])
    assert client.post("/extract", json={"urls": ["https://a.example/"], "find": ["x"] * 21}).status_code == 422
