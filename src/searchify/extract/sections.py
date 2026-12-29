"""Find on a page: of a long page, only the parts that hold the words asked for.

A caller that looks for a fact on a page of 100,000 characters sends the words it
looks for (`find`). A page that fits in `max_chars` comes back whole. A longer one
comes back as the paragraphs, list items and table rows that hold a word, each with
its neighbours and under its headings, and every gap is marked in the text:

    [... 12,345 characters not shown ...]

The document then carries `partial: true` and a `found` block: how often each word
was met, how much is shown, and an outline of the page (heading, size, matches), so
the caller can see what it did not get and ask again with other words or without
`find`. Nothing is guessed: plain word matching, no model. The cached page stays whole.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Dict, List, Optional, Tuple

MAX_WORDS = 20
MAX_WORD_CHARS = 100
DEFAULT_MAX_CHARS = 12_000
CONTEXT = 1  # neighbours shown before and after a part that matches
LONG_BLOCK = 1_500  # a longer block of several lines (table, list) is taken line by line
LONG_LINE = 3_000  # a longer single line is taken in pieces
PIECE = 600
OUTLINE_MAX = 60
_HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
_BLANK = re.compile(r"\n[ \t]*\n+")


def _fold(text: str) -> str:
    """Lower case and without accents, so `cafe` finds `Café`."""
    text = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def clean_words(words: List[str]) -> List[str]:
    """The words as they are matched: trimmed, folded, no empty ones, no doubles."""
    out: List[str] = []
    for word in words or []:
        folded = _fold(str(word).strip()[:MAX_WORD_CHARS])
        if folded and folded not in out:
            out.append(folded)
    return out[:MAX_WORDS]


def _pieces(line: str) -> List[str]:
    """A very long line in pieces of about PIECE characters, cut at a space."""
    out, start = [], 0
    while len(line) - start > PIECE * 1.5:
        cut = line.rfind(" ", start + PIECE // 2, start + PIECE)
        cut = cut if cut > start else start + PIECE
        out.append(line[start:cut])
        start = cut
    out.append(line[start:])
    return out


class _Block:
    __slots__ = ("text", "level", "trail", "head", "sep")

    def __init__(self, text: str, level: int, trail: Tuple[int, ...], head: Tuple[int, ...], sep: str):
        self.text = text
        self.level = level  # 1-6 for a heading, 0 for text
        self.trail = trail  # the headings above it, as block numbers
        self.head = head  # the header rows of its table, as block numbers
        self.sep = sep  # what joins it to the block before it


def _blocks(content: str) -> List[_Block]:
    blocks: List[_Block] = []
    trail: List[Tuple[int, int]] = []  # (level, block number) of the headings we are under

    def add(text: str, sep: str, head: Tuple[int, ...] = ()) -> None:
        match = _HEADING.match(text) if "\n" not in text else None
        level = len(match.group(1)) if match else 0
        if level:
            while trail and trail[-1][0] >= level:
                trail.pop()
        blocks.append(_Block(text, level, tuple(n for _, n in trail), head, sep))
        if level:
            trail.append((level, len(blocks) - 1))

    for para in _BLANK.split(content.strip("\n")):
        if not para.strip():
            continue
        lines = para.split("\n")
        if _HEADING.match(lines[0]) and len(lines) > 1:  # a heading with text right under it
            add(lines[0], "\n\n")
            para, lines = "\n".join(lines[1:]), lines[1:]
            first_sep = "\n"
        else:
            first_sep = "\n\n"
        if len(lines) > 1 and len(para) > LONG_BLOCK:
            table = lines[0].lstrip().startswith("|") and len(lines) > 2
            start = len(blocks)
            head = (start, start + 1) if table else ()
            for i, line in enumerate(lines):
                add(line, first_sep if i == 0 else "\n", head if table and i > 1 else ())
        elif len(lines) == 1 and len(para) > LONG_LINE:
            for i, piece in enumerate(_pieces(para)):
                add(piece, first_sep if i == 0 else "")
        else:
            add(para, first_sep)
    return blocks


def _outline(blocks: List[_Block], hits: List[int]) -> List[Dict]:
    """The headings of the page with the size of what stands under each and how many
    of its parts match. The deepest levels go first when there are too many."""
    heads = [i for i, b in enumerate(blocks) if b.level]
    for deepest in (6, 3, 2, 1):
        kept = [i for i in heads if blocks[i].level <= deepest]
        if len(kept) <= OUTLINE_MAX:
            break
    kept = kept[:OUTLINE_MAX]
    out = []
    for n, i in enumerate(kept):
        end = kept[n + 1] if n + 1 < len(kept) else len(blocks)
        out.append({
            "level": blocks[i].level,
            "title": _HEADING.match(blocks[i].text).group(2)[:200],
            "chars": sum(len(b.text) + len(b.sep) for b in blocks[i + 1:end]),
            "matches": sum(1 for j in range(i, end) if hits[j]),
        })
    return out


def find_in_text(content: str, words: List[str], max_chars: int = DEFAULT_MAX_CHARS
                 ) -> Tuple[str, Dict, bool]:
    """(text, found, partial). `text` is `content` itself when it fits in `max_chars`
    or when `words` is empty; else the parts that match, gaps marked."""
    words = clean_words(words)
    found: Dict = {"words": words, "matches": {}, "chars_total": len(content)}
    if not words:
        return content, found, False
    if len(content) <= max_chars:
        folded = _fold(content)
        found["matches"] = {w: folded.count(w) for w in words}
        found["chars_shown"] = len(content)
        return content, found, False

    blocks = _blocks(content)
    folded_blocks = [_fold(b.text) for b in blocks]
    which = [[w for w in words if w in text] for text in folded_blocks]
    hits = [len(ws) for ws in which]
    found["matches"] = {w: sum(1 for ws in which if w in ws) for w in words}
    matched = [i for i, n in enumerate(hits) if n]

    # Parts that hold more of the words first; within that, in the order of the page.
    chosen: set = set()
    used = 0
    shown = 0
    for i in sorted(matched, key=lambda i: (-hits[i], i)):
        want = set(range(max(0, i - CONTEXT), min(len(blocks), i + CONTEXT + 1)))
        want -= {j for j in want if j > i and blocks[j].level}  # not the heading of what follows
        want |= set(blocks[i].trail) | set(blocks[i].head)
        new = want - chosen
        cost = sum(len(blocks[j].text) + 2 for j in new)
        if used + cost > max_chars and chosen:
            continue
        if cost > max_chars:  # one part alone is larger than the limit: itself, without neighbours
            new = ({i} | set(blocks[i].trail)) - chosen
            cost = sum(len(blocks[j].text) + 2 for j in new)
        chosen |= new
        used += cost
        shown += 1

    parts: List[str] = []
    skipped = 0
    for i, block in enumerate(blocks):
        if i not in chosen:
            skipped += len(block.text) + len(block.sep)
            continue
        if skipped:
            parts.append(f"\n\n[... {skipped:,} characters not shown ...]\n\n")
            skipped = 0
        elif parts:
            parts.append(block.sep)
        parts.append(block.text)
    if skipped:
        parts.append(f"\n\n[... {skipped:,} characters not shown ...]")
    text = "".join(parts).strip("\n")
    found.update({
        "chars_shown": sum(len(blocks[i].text) for i in chosen),
        "parts_matched": len(matched),
        "parts_shown": shown,
        "outline": _outline(blocks, hits),
    })
    return text, found, True


def focus(doc: Dict, words: Optional[List[str]], max_chars: int = DEFAULT_MAX_CHARS) -> Dict:
    """A copy of the document with `content` as `find_in_text` gives it, plus `found`
    and, when parts are left out, `partial: true`. The document itself is not changed."""
    if not clean_words(words or []):
        return doc
    text, found, partial = find_in_text(doc.get("content") or "", words or [], max_chars)
    out = dict(doc, content=text, found=found)
    if partial:
        out["partial"] = True
    return out
