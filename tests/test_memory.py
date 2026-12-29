"""Memory limits: where pages are read, what the cache holds, when helpers end."""
import time
from concurrent.futures import ThreadPoolExecutor

from searchify.extract import htmltext, reader


def _page(words: int) -> str:
    return "<html><body><article>" + "".join(
        f"<p>Paragraph {i} of a page with enough plain words to count as text.</p>" for i in range(words)
    ) + "</article></body></html>"


def test_a_rendered_page_is_read_in_a_helper_and_never_cut(monkeypatch):
    seen = []

    def in_helper(fn, html, *args, timeout):
        seen.append((fn, len(html)))
        return fn(html, *args)

    monkeypatch.setattr(htmltext, "in_helper", in_helper)
    monkeypatch.setattr(reader, "READER_MAX_BYTES", 5000)  # the limit for loaded pages does not apply
    html = _page(500)
    doc = reader._rendered_document(html, "https://a.example/", "text")
    assert seen == [(reader.reader_document, len(html))]
    assert "Paragraph 499 " in doc["content"]


def test_a_large_page_gets_a_fresh_helper_and_a_normal_page_the_shared_ones(monkeypatch):
    shared = ThreadPoolExecutor(1)
    fresh = []

    def started():
        fresh.append(ThreadPoolExecutor(1))
        return fresh[-1]

    monkeypatch.setattr(htmltext, "_extract_pool", lambda: shared)
    monkeypatch.setattr(htmltext, "_started_helper", started)
    monkeypatch.setattr(htmltext, "_HEAVY_NEXT", None)
    monkeypatch.setattr(htmltext, "HEAVY_CHARS", 100)
    assert htmltext.in_helper(len, "x" * 10, timeout=5) == 10
    assert fresh == []
    assert htmltext.in_helper(len, "x" * 200, timeout=5) == 200
    assert len(fresh) == 2  # the one that read the page, and the next one started ahead
    assert fresh[0]._shutdown and not fresh[1]._shutdown
    assert htmltext._HEAVY_NEXT is fresh[1]
    assert htmltext.in_helper(len, "x" * 300, timeout=5) == 300
    assert fresh[1]._shutdown and len(fresh) == 3
    for pool in fresh + [shared]:
        pool.shutdown()


def test_helpers_end_after_a_quiet_spell_and_not_while_a_page_is_read(monkeypatch):
    pool = ThreadPoolExecutor(1)
    monkeypatch.setattr(htmltext, "_EXTRACT_POOL", pool)
    monkeypatch.setattr(htmltext, "_HEAVY_NEXT", None)
    monkeypatch.setattr(htmltext, "_LAST_USED", time.monotonic())
    assert htmltext.close_idle_pools(60) is False  # used a moment ago
    monkeypatch.setattr(htmltext, "_ACTIVE", 1)
    assert htmltext.close_idle_pools(0) is False  # a page is being read
    monkeypatch.setattr(htmltext, "_ACTIVE", 0)
    assert htmltext.close_idle_pools(0) is True
    assert htmltext._EXTRACT_POOL is None and pool._shutdown


def test_the_document_cache_holds_compressed_copies_and_counts_their_real_size():
    cache = htmltext.PageCache(10, 60, max_bytes=20_000, packed=True)
    doc = {"url": "https://a.example/", "content": "word " * 20_000, "links": [{"text": "a", "url": "b"}]}
    cache.put("k", doc)
    got = cache.get("k")
    assert got == doc and got is not doc
    got["content"] = "changed"  # a caller's change never reaches the cache
    assert cache.get("k") == doc
    assert cache._total < 2_000  # 100,000 characters of repeated text, compressed
    for i in range(40):  # 40 documents that do not compress: the limit is real bytes
        cache.put(f"r{i}", {"content": "".join(chr(33 + (i * 7 + j * j) % 90) for j in range(3000))})
    assert cache._total <= 20_000 and len(cache._data) < 41
