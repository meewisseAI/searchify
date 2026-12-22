"""Repeated blocks in a page that each hold an address: a list of shops, clubs or dealers
that the page shows as HTML and not as data. Pure function on HTML, also on HTML inside a
script (map markers often carry their text that way)."""

from __future__ import annotations

import re
import time
from collections import defaultdict
from typing import Dict, List

from .fulltext import full_text

MAX_CARDS, MAX_LINES, MAX_CARD_CHARS = 5000, 20, 2500
MAX_SECONDS = 4.0  # a page built to be slow gives what was found by then
_SHOP = re.compile(r"dealer|store|shop|retailer|location|result|winkel|filiale|h[aä]ndler", re.I)
_CODE = re.compile(r"\b\d{4} ?[A-Z]{2}\b|\b[A-Z]{1,2}\d[A-Z\d]? ?\d[A-Z]{2}\b|\b(?:[A-Z]{1,2}-)?\d{4,5}\b|\b\d{2}-\d{3}\b|\b\d{3} \d{2}\b")
_PLACE = re.compile(r"[^\W\d]{3,}")
_NAME = re.compile(r"name|title|naam|heading", re.I)
_COORD = re.compile(r"^(?:data-)?(?:\w+-)?(lat|latitude|lng|lon|long|longitude)$", re.I)


def _classes(node) -> List[str]:
    return (node.get("class") or "").split()


def _is_address(text: str) -> bool:
    lines = text.split("\n")
    # the town may stand on the line after its postcode
    if not any(_CODE.search(line) and _PLACE.search(line + " " + after) for line, after in zip(lines, lines[1:] + [""])):
        return False
    # a bare number may be a year or a price: then a house number has to be there too
    return bool(re.search(r"\d[ -]?[A-Z]{2}\b", text)) or len(re.findall(r"\d+", text)) > 1


def _parts(node) -> List[str]:
    """Every separate piece of text, so <span>street</span><span>city</span> stay apart."""
    out = []
    for piece in node.xpath(".//text()[not(ancestor::script or ancestor::style or ancestor::svg)]"):
        piece = " ".join(piece.split())
        if piece and (not out or out[-1] != piece):
            out.append(piece[:250])
        if len(out) >= MAX_LINES:
            break
    return out


def _named(child) -> bool:
    return isinstance(child.tag, str) and (child.tag in ("h1", "h2", "h3", "h4", "h5", "h6")
                                           or any(_NAME.search(c) for c in _classes(child)))


def _card(node) -> Dict:
    name = ""
    for child in node.iter():
        if _named(child):
            inner = next((c for c in child.iterdescendants() if _named(c) and c.text_content().strip()), child)
            got = " ".join(inner.text_content().split())
            if 1 < len(got) < 120:
                name = got
                break
    links, data = [], {}
    for child in node.iter():
        if not isinstance(child.tag, str):
            continue
        href = child.get("href") if child.tag == "a" else None
        if href and len(links) < 12 and re.match(r"(https?:|mailto:|tel:|//|www\.)", href.strip(), re.I):
            links.append(href.strip()[:300])
        for key, value in child.attrib.items():
            hit = _COORD.match(key)
            if hit and re.match(r"^-?\d+(\.\d+)?$", value.strip()):
                data.setdefault("lat" if hit.group(1).lower().startswith("lat") else "lng", float(value))
    hidden = {"hidden": True} if node.get("data-searchify-hidden") else {}
    return {"name": name, "lines": _parts(node), "links": links, **data, **hidden}


def cards(html: str) -> List[Dict]:
    from lxml import html as lxml_html  # noqa: PLC0415

    if not html or not html.strip():
        return []
    if not re.match(r"\s*<", html):  # a script: keep what looks like HTML in its strings
        html = "<div>" + html.replace("\\/", "/").replace('\\"', '"').replace("\\n", "\n") + "</div>"
    try:
        tree = lxml_html.fromstring(html, parser=lxml_html.HTMLParser(huge_tree=True))
    except Exception:  # noqa: BLE001
        return []
    groups = defaultdict(list)
    for node in tree.iter("li", "div", "article", "tr", "section", "a", "address", "p", "td"):
        if node.tag == "tr" and not _classes(node):
            groups[("tr", "")].append(node)
        for name in _classes(node)[:4]:
            groups[(node.tag, name)].append(node)
    best, best_score = [], (0, 0)
    end = time.monotonic() + MAX_SECONDS
    for (_, name), nodes in sorted(groups.items(), key=lambda g: -len(g[1])):
        if time.monotonic() > end:
            break
        # one or two blocks count only when they are called a shop and stand in the page itself
        if len(nodes) < 3 and not (_SHOP.search(name) and not any(
                up.tag in ("header", "footer", "nav") for up in nodes[0].iterancestors())):
            continue
        if len(nodes) < best_score[0] * 0.8:
            continue
        inside = set(map(id, nodes))
        if any(id(up) in inside for up in nodes[len(nodes) // 2].iterancestors()):
            continue
        sample = nodes[:: max(1, len(nodes) // 25)]
        texts = [full_text(n, MAX_CARD_CHARS + 1) for n in sample]
        if sum(_is_address(t) and len(t) <= MAX_CARD_CHARS for t in texts) < 0.6 * len(sample):
            continue
        # most blocks; with as many, the one that says most (the block around the address)
        score = (len(nodes), sum(map(len, texts)) / len(texts))
        if score[0] > best_score[0] * 1.2 or score[1] > best_score[1]:
            best, best_score = nodes, score
    return [_card(node) for node in best[:MAX_CARDS]]
