"""Use a page like a visitor and keep the data it loads: open it, type into its search
field, and return the answers of its background requests (XHR/fetch), the page after each
search, and the address blocks it shows (cards.py).

Store finders and similar pages show their list only this way. Nothing is taken out of
the page to call its data source separately: no key, token or header is reused. The page
runs in the same guarded context as render.try_render_direct (public targets only,
through the egress proxy).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Dict, List, Optional

from . import render
from .cards import cards

MAX_SEARCHES = 8  # per request; the caller sends more requests for more places
LOAD_S, SEARCH_S = 20.0, 12.0
MAX_BODY, MAX_TOTAL = 8_000_000, 24_000_000  # bytes of answers; the pages' HTML has the same limits
_NOISE = re.compile(r"cookielaw|onetrust|cookiebot|usercentrics|google-analytics|googletagmanager|doubleclick"
                    r"|facebook|hotjar|clarity\.ms|sentry|klaviyo|/gen_204|recaptcha|challenges\.cloudflare|google\.internal\.maps|maps\.googleapis\.com|places\.googleapis\.com|api\.mapbox\.com|dynamicyield|go-mpulse|i18n|translation", re.I)
_REFUSE = re.compile(r"^\W*(alles? )?(weiger\w*|afwijzen|(alles )?ablehnen|reject( all)?( cookies)?|decline( all)?|deny( all)?"
                     r"|refuse( all)?|tout refuser|(alleen|only|nur) (de )?(noodzakelijke?|necessary|essenti\w+|notwendige\w*)( cookies)?"
                     r"|continue without accepting|doorgaan zonder( te)? accepteren)\W*$", re.I)
_MORE = re.compile(r"^\W*(toon|laad|bekijk|load|show|view|mehr|voir)?\s*(meer|more|mehr|plus)\b(?!.*\b(info\w*|details?|about|over|lezen|lesen|read|erfahren|savoir)\b).{0,25}$", re.I)
# scores every visible text field: the words people see near a place search count, a site search or newsletter loses
_FIELD_JS = r"""() => {
  const good = /post ?code|postal|\bzip|plaats|\bstad\b|woonplaats|city|town|locati|location|address|adres|\bort\b|plz|ville|near|buurt|region/i;
  const shop = /dealer|store|winkel|shop|retailer|verkooppunt|locator|h[aä]ndler|finder/i;
  const bad = /newsletter|nieuwsbrief|e-?mail|password|coupon|product|vendor|first|last|phone/i;
  let best = null;
  for (const e of document.querySelectorAll('input,textarea')) {
    if (!['text', 'search', 'tel', 'number', ''].includes(e.getAttribute('type') || '')) continue;
    const r = e.getBoundingClientRect(); if (r.width < 40 || r.height < 10 || e.disabled || e.readOnly) continue;
    if (getComputedStyle(e).visibility === 'hidden') continue;
    const own = [e.placeholder, e.name, e.id, e.getAttribute('aria-label'), e.className, e.autocomplete, ...[...(e.labels || [])].map(l => l.innerText)].join(' ');
    let around = '', p = e.parentElement; for (let i = 0; i < 4 && p; i++, p = p.parentElement) around += ' ' + p.id + ' ' + (p.getAttribute('class') || '') + ' ' + (p.getAttribute('action') || '');
    let s = (good.test(own) ? 4 : 0) + (shop.test(own) ? 3 : 0) + (good.test(around) ? 1 : 0) + (shop.test(around) ? 2 : 0) - (bad.test(own) ? 6 : 0) - (e.closest('header,nav,footer') ? 3 : 0);
    if (s > 2 && (!best || s > best.s)) best = { s, e, label: (e.placeholder || e.getAttribute('aria-label') || e.name || e.id || '').slice(0, 80) };
  }
  if (!best) return null;
  best.e.setAttribute('data-searchify-field', '1');
  return { score: best.s, label: best.label };
}"""


async def _click_text(page, pattern, stay: bool = False) -> bool:
    """`stay`: skip links that lead to another page."""
    for frame in page.frames:
        try:
            for button in (await frame.query_selector_all("button, a[role=button], [type=button], [type=submit], a.button, a.btn"))[:150]:
                href = (await button.get_attribute("href") or "") if stay else ""
                if href and not href.lower().startswith(("#", "javascript:")):
                    continue
                text = " ".join(((await button.inner_text()) or "").split())
                if text and len(text) < 60 and pattern.search(text) and await button.is_visible():
                    await button.click(timeout=1500)
                    return True
        except Exception:  # noqa: BLE001 - frame gone or button covered
            continue
    return False


async def _field(page):
    best = None
    for frame in page.frames:
        try:
            found = await frame.evaluate(_FIELD_JS)
        except Exception:  # noqa: BLE001
            continue
        if found and (best is None or found["score"] > best[0]["score"]):
            best = (found, frame)
    return best


# marks what the visitor does not see, so a list the page filters after a search can be told apart
_HIDDEN_JS = r"""() => { for (const e of document.querySelectorAll('li[class],div[class],article[class],tr,section[class],a[class]')) {
  if (e.checkVisibility && !e.checkVisibility()) e.setAttribute('data-searchify-hidden', '1'); else e.removeAttribute('data-searchify-hidden'); } }"""


def _is_json(text: str) -> bool:
    try:
        json.loads(text)
        return True
    except (ValueError, RecursionError):
        return False


async def _suggestion(page) -> bool:
    for frame in page.frames:
        try:
            for item in await frame.query_selector_all(
                    ".pac-item, [role=option], [role=listbox] li, .ui-menu-item, .autocomplete-suggestion"):
                if await item.is_visible():
                    return True
        except Exception:  # noqa: BLE001
            continue
    return False


async def _capture(url: str, searches: List[str], country: str, more: int, deadline: float) -> Dict:
    browser = await render._ENGINE.shared_browser()
    port = await render._ENGINE.egress_port()
    lang = {"NL": "nl-NL", "BE": "nl-BE", "DE": "de-DE", "AT": "de-AT", "FR": "fr-FR"}.get(country, "en-US")
    ctx = await browser.new_context(
        proxy={"server": f"http://127.0.0.1:{port}", "bypass": "<-loopback>"},
        user_agent=render._UA_DIRECT.format(ver=browser.version), locale=lang,
        service_workers="block", viewport={"width": 1366, "height": 900})
    out: Dict = {"url": url, "final_url": None, "field": None, "searches": [], "responses": [], "pages": []}
    state = {"after": None, "total": 0, "html": 0, "seen": None, "last": time.monotonic(), "open": 0}

    async def keep(resp) -> None:
        req = resp.request
        if req.resource_type not in ("xhr", "fetch") or _NOISE.search(resp.url):
            return
        state["open"] += 1
        after = state["after"]
        try:
            if resp.status >= 400:
                out["responses"].append({"url": resp.url, "status": resp.status, "after": after, "body": None})
                return
            if not re.search(r"json|html|text|javascript|xml", resp.headers.get("content-type", "json"), re.I):
                return
            body = await resp.body()
            if body and len(body) <= MAX_BODY and state["total"] + len(body) <= MAX_TOTAL:
                state["total"] += len(body)
                out["responses"].append({"url": resp.url, "status": resp.status, "after": after,
                                         "body": body.decode("utf-8-sig", "replace")})
        except Exception:  # noqa: BLE001 - redirect or page closed
            pass
        finally:
            state["open"] -= 1
            state["last"] = time.monotonic()

    async def quiet(at_most: float, still: float = 1.2) -> None:
        end = min(deadline, time.monotonic() + at_most)
        start = state["last"] = time.monotonic()
        while time.monotonic() < end:
            await asyncio.sleep(0.2)
            now = time.monotonic()
            if not state["open"] and now - state["last"] > still and now - start > still:
                return

    async def snapshot(page) -> None:
        parts = []
        for frame in page.frames:
            if frame.url.startswith("http"):
                try:
                    await frame.evaluate(_HIDDEN_JS)
                    parts.append(await frame.content())
                except Exception:  # noqa: BLE001 - frame gone
                    continue
        html = "\n".join(parts)
        if hash(html) == state["seen"]:
            return
        state["seen"] = hash(html)
        shown = await asyncio.to_thread(lambda: max((cards(p) for p in parts), key=len, default=[]))
        keep_html = len(html) <= MAX_BODY and state["html"] + len(html) <= MAX_TOTAL
        state["html"] += len(html) if keep_html else 0
        out["pages"].append({"after": state["after"], "html": html if keep_html else "", "cards": shown})

    try:
        await ctx.add_init_script(render._INIT_JS)
        await ctx.route("**/*", render._skip_heavy)
        page = await ctx.new_page()
        page.on("response", lambda r: asyncio.ensure_future(keep(r)))
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=int(LOAD_S * 1000))
        out["status"] = resp.status if resp else None
        if resp and resp.status >= 400:
            out["error"] = f"HTTP {resp.status}"
            return out
        await quiet(8.0, 1.5)
        if await _click_text(page, _REFUSE):
            await quiet(3.0)
        await snapshot(page)
        found = await _field(page)
        out["field"] = found[0]["label"] if found else None
        if searches and not found:
            out["error"] = "no_search_field"
        for place in searches if found else []:
            if deadline - time.monotonic() < 4:
                out["error"] = "timeout"
                break
            state["after"] = place
            try:
                try:
                    box = await found[1].query_selector("[data-searchify-field]")
                except Exception:  # noqa: BLE001 - frame gone
                    box = None
                if box is None:  # the page rebuilt itself, or a click led away: back to the finder
                    again = await _field(page)
                    if again is None:
                        await page.goto(url, wait_until="domcontentloaded", timeout=int(LOAD_S * 1000))
                        await quiet(6.0, 1.5)
                        again = await _field(page)
                    found = again or found
                    box = await found[1].query_selector("[data-searchify-field]")
                await box.focus()
                await box.fill("")
                await box.type(place, delay=45)
                await asyncio.sleep(1.5)
                before = len(out["responses"])
                if await _suggestion(page):
                    await page.keyboard.press("ArrowDown")
                await page.keyboard.press("Enter")
                await quiet(6.0)
                await snapshot(page)
                if len(out["responses"]) == before:  # Enter did nothing: the button beside the field
                    clicked = await found[1].evaluate(r"""() => { const e = document.querySelector('[data-searchify-field]'); let p = e && e.parentElement;
                      for (let i = 0; i < 5 && p; i++, p = p.parentElement) { const b = [...p.querySelectorAll('button,[type=submit],a[role=button]')].find(x => x.offsetWidth && !/clear|reset|wis|close|sluit/i.test(x.innerText + x.className + (x.getAttribute('aria-label') || '')));
                        if (b) { b.click(); return true; } } return false; }""")
                    if clicked:
                        await quiet(6.0)
                for _ in range(more):
                    n = len(out["responses"])
                    if deadline - time.monotonic() < 4 or not await _click_text(page, _MORE, stay=True):
                        break
                    await quiet(4.0)
                    if len(out["responses"]) == n:
                        break
                if not await asyncio.to_thread(render.url_allowed, page.url):
                    return {"url": url, "error": "address_blocked", "searches": [], "responses": [], "pages": []}
                await snapshot(page)
                out["searches"].append(place)
            except Exception as exc:  # noqa: BLE001 - this place failed, the next may work
                out.setdefault("failed_searches", []).append({"place": place, "error": type(exc).__name__})
        if not await asyncio.to_thread(render.url_allowed, page.url):
            return {"url": url, "error": "address_blocked", "searches": [], "responses": [], "pages": []}
        out["final_url"] = page.url
        for r in out["responses"]:  # HTML or map-marker script instead of data
            if r["body"] and "<" in r["body"] and not await asyncio.to_thread(_is_json, r["body"]):
                r["cards"] = await asyncio.to_thread(cards, r["body"])
                r["body"] = None
        return out
    except Exception as exc:  # noqa: BLE001
        out["error"] = "timeout" if "Timeout" in type(exc).__name__ else "load_failed"
        return out
    finally:
        try:
            await ctx.close()
        except Exception:  # noqa: BLE001
            pass


def capture(url: str, searches: Optional[List[str]] = None, country: str = "", more: int = 5) -> Dict:
    """{url, final_url, status, field, searches (done), responses: [{url, status, after, body, cards?}],
    pages: [{after, html, cards}], error?}. `after` is the place typed before that, or None."""
    searches = list(searches or [])[:MAX_SEARCHES]
    empty = {"url": url, "searches": [], "responses": [], "pages": []}
    if not render.direct_enabled():
        return {**empty, "error": "browser_off"}
    if not render.url_allowed(url):
        return {**empty, "error": "address_blocked"}
    if not render._DIRECT_SEM.acquire(timeout=30):
        return {**empty, "error": "busy"}
    limit = LOAD_S + 15 + len(searches) * (SEARCH_S + 2 * more)
    try:
        got = render._ENGINE.run(lambda: _capture(url, searches, country.upper(), more, time.monotonic() + limit), limit + 5)
    finally:
        render._DIRECT_SEM.release()
    if got is None:
        return {**empty, "error": "browser_missing" if render.browser_missing() else "timeout"}
    return got
