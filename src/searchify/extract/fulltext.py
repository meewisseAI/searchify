"""The whole visible text of a page, one block per line, nothing left out.

`content` is the main text: menus, footers and side columns are dropped, which is
right for reading and wrong for facts. Contact details usually sit in the footer.
`full_text` keeps everything, so a caller can pick such facts itself.
"""

from __future__ import annotations

import re

MAX_CHARS = 200_000
_SKIP = {"script", "style", "noscript", "template", "svg", "head", "iframe", "object"}
_INLINE = {"a", "abbr", "acronym", "b", "bdi", "bdo", "big", "cite", "code", "data", "del", "dfn", "em",
           "font", "i", "ins", "kbd", "label", "mark", "q", "s", "samp", "small", "span", "strong", "sub",
           "sup", "time", "tt", "u", "var", "wbr", "img", "picture", "source"}


# two of these side by side without a space are usually two things, not one word
_APART = {"a", "span", "label"}


_EMAIL = re.compile(r"[^@\s<>\"']+@[^@\s<>\"']+\.[^@\s<>\"']+")


def hidden_email(code: str) -> str:
    """The address behind Cloudflare's "[email protected]": the first byte is the key,
    every further byte is one character xor that key. "" when it is not an address."""
    try:
        raw = bytes.fromhex(code.strip())
        out = bytes(b ^ raw[0] for b in raw[1:]).decode("utf-8")
    except (ValueError, IndexError):
        return ""
    return out if len(out) <= 254 and _EMAIL.fullmatch(out) else ""


def full_text(tree, max_chars: int = MAX_CHARS) -> str:
    if tree is None:
        return ""
    from lxml import etree  # noqa: PLC0415

    parts: list = []
    size = 0  # text so far: a caller that wants little does not pay for the whole page
    skipping = None  # the element whose content is being left out
    for event, node in etree.iterwalk(tree, events=("start", "end", "comment", "pi")):
        tag = node.tag if isinstance(node.tag, str) else None
        if event == "start":
            if skipping is not None:
                continue
            if tag in _SKIP:
                skipping = node
                continue
            if tag not in _INLINE:
                parts.append("\t" if tag in ("td", "th") else "\n")
            if size > 2 * max_chars:
                break
            email = hidden_email(node.get("data-cfemail") or "") if tag else ""
            if email:  # the address itself, in place of the "[email protected]" inside
                size += len(email)
                parts.append(email)
                skipping = node
                continue
            if node.text:
                size += len(node.text.strip())
                parts.append(" ".join(f"_{node.text}_".split())[1:-1])
            continue
        if skipping is node:
            skipping = None
        if skipping is not None:
            continue
        if event == "end" and tag not in _INLINE and tag not in ("td", "th"):
            parts.append("\n")
        if event == "end" and tag in _APART and not node.tail:
            after = node.getnext()
            if after is not None and after.tag in _APART:
                parts.append(" ")
        if node.tail and node is not tree:
            size += len(node.tail.strip())
            parts.append(" ".join(f"_{node.tail}_".split())[1:-1])
    lines = ("\t".join(" ".join(cell.split()) for cell in line.split("\t")).strip()
             for line in "".join(parts).split("\n"))
    return "\n".join(line for line in lines if line)[:max_chars]
