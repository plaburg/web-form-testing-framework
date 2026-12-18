"""Page-element checks: what a visitor's browser meets besides the form fields.

Covers script errors, failed network requests, broken images and links, unnamed buttons, duplicate
ids, labels pointing nowhere, missing title/lang/viewport/h1, mixed content and mobile overflow.
Every check is recorded as a normal result with the examined page as input and the offenders as
output, so it shows up in reports, the dashboard and `inspect` like any other test."""
import re
import time
from urllib.parse import urldefrag, urljoin, urlparse

PAGE_JS = """() => {
  const txt = e => (e.getAttribute('aria-label') || e.getAttribute('title') || e.textContent || '').trim();
  const sel = e => e.id ? '#' + e.id : e.tagName.toLowerCase() + (e.getAttribute('name') ? '[name=' + e.getAttribute('name') + ']' : '');
  const out = {};
  out.title = document.title.trim();
  out.lang = document.documentElement.getAttribute('lang') || '';
  out.viewport = !!document.querySelector('meta[name=viewport]');
  out.h1 = document.querySelectorAll('h1').length;
  const hs = [...document.querySelectorAll('h1,h2,h3,h4,h5,h6')].map(h => +h.tagName[1]);
  out.skipped = hs.map((l, i) => i && l > hs[i - 1] + 1 ? 'h' + hs[i - 1] + ' -> h' + l : null).filter(Boolean);
  const ids = {};
  document.querySelectorAll('[id]').forEach(e => ids[e.id] = (ids[e.id] || 0) + 1);
  out.dupIds = Object.keys(ids).filter(k => ids[k] > 1);
  out.imgs = [...document.images].map(i => ({src: i.currentSrc || i.src, alt: i.getAttribute('alt'),
    broken: i.complete && i.naturalWidth === 0 && !!(i.currentSrc || i.src)}));
  out.links = [...document.querySelectorAll('a')].map(a => ({href: a.getAttribute('href'), abs: a.href,
    named: !!(txt(a) || a.querySelector('img[alt]:not([alt=""])'))}));
  out.buttons = [...document.querySelectorAll('button,[role=button],input[type=submit],input[type=button]')]
    .filter(b => !(txt(b) || b.value)).map(sel);
  out.labelFor = [...document.querySelectorAll('label[for]')].filter(l => !document.getElementById(l.getAttribute('for')))
    .map(l => l.getAttribute('for'));
  out.http = [...document.querySelectorAll('[src],[href]')].map(e => e.getAttribute('src') || e.getAttribute('href'))
    .filter(u => u && u.startsWith('http://'));
  return out;
}"""

SKIP_LINK = re.compile(r"^(#|mailto:|tel:|javascript:|data:)", re.I)
RISKY_LINK = re.compile(r"log-?out|sign-?out|delete|remove|unsubscribe", re.I)   # a GET could change state
MAX_LINKS = 25
MAX_EXTERNAL = 15
MAX_BUTTONS = 12
BOT_BLOCKED = (401, 403, 405, 429, 999)
BUTTON_SEL = "button,[role=button],input[type=button]"


def _fmt(items, cap=20):
    items = [str(i) for i in items]
    return "; ".join(items[:cap]) + (f"; (+{len(items) - cap} more)" if len(items) > cap else "") if items else "none"


def run_checks(s):
    """s is a webtester Session that has already opened the page."""
    page = s.browser.new_page()
    console, failed, bad_status = [], [], []
    page.on("console", lambda m: console.append(m.text[:200]) if m.type == "error" else None)
    page.on("pageerror", lambda e: console.append("Uncaught: " + str(e)[:200]))
    page.on("requestfailed", lambda r: failed.append(f"{r.url[:120]} ({r.failure})")
            if "ERR_ABORTED" not in str(r.failure) else None)
    page.on("response", lambda r: bad_status.append(f"{r.status} {r.url[:120]}") if r.status >= 400 else None)
    try:
        s._goto(page, s.url)
        data = page.evaluate(PAGE_JS)
        page.set_viewport_size({"width": 375, "height": 667})
        page.wait_for_timeout(300)
        overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
    finally:
        page.close()
    for line in console + failed + bad_status:
        s.progress("    page event: " + line)

    def check(title, offenders, technique, severity, examined, expected="none found"):
        s.add("elements", title, "failed" if offenders else "passed", "", technique, expected,
              f"{len(offenders)} found" if offenders else "none found", severity, started=time.time(),
              inputs={"page": s.url, "examined": examined},
              outputs={"problems": _fmt(offenders)})

    check("No script errors in the browser console", console, "Console", "major", "console + uncaught errors during load")
    check("No failed network requests during load", failed, "Network", "major", "requests that never completed")
    check("No resource answers with an HTTP error (4xx/5xx)", bad_status, "Network", "major", "responses while loading")
    imgs = data["imgs"]
    check("Images load (none broken)", [i["src"] for i in imgs if i["broken"]], "Images", "major", f"{len(imgs)} image(s)")
    check("Images have alt text", [i["src"] for i in imgs if i["alt"] is None], "Accessibility", "minor",
          f"{len(imgs)} image(s)")
    links = data["links"]
    check("Links have a destination", [l["abs"] or "(no href)" for l in links
                                       if not l["href"] or l["href"].strip() in ("#", "")], "Links", "minor",
          f"{len(links)} link(s)")
    check("Links have readable text", [l["href"] or "(no href)" for l in links if not l["named"]],
          "Accessibility", "minor", f"{len(links)} link(s)")
    check("Buttons have an accessible name", data["buttons"], "Accessibility", "major", "buttons and button-like controls")
    check("Element ids are unique", data["dupIds"], "HTML", "major", "all id attributes")
    check("Every <label for> points to an existing control", data["labelFor"], "HTML", "major", "label[for] attributes")
    check("Page has a <title>", [] if data["title"] else ["missing or empty"], "HTML", "minor", "document title")
    check("Page declares its language (<html lang>)", [] if data["lang"] else ["missing"], "Accessibility", "minor",
          "html lang attribute")
    check("Page has a mobile viewport meta tag", [] if data["viewport"] else ["missing"], "HTML", "minor",
          "meta viewport")
    check("Page has exactly one <h1>", [] if data["h1"] == 1 else [f"{data['h1']} found"], "HTML", "minor", "h1 headings")
    check("Heading levels do not skip", data["skipped"], "Accessibility", "minor", "h1-h6 order")
    if urlparse(s.url).scheme == "https":
        check("No insecure (http://) resources on an https page", data["http"], "Security", "major", "src/href values")
    check("No horizontal scrolling at phone width (375 px)",
          [f"page is {overflow}px wider than the screen"] if overflow > 1 else [], "Responsive", "minor",
          "viewport 375x667")

    origin = urlparse(s.url).netloc
    targets = []
    for l in links:
        href = (l["href"] or "").strip()
        if not href or SKIP_LINK.match(href) or RISKY_LINK.search(href):
            continue
        url = urldefrag(urljoin(s.url, href))[0]
        if urlparse(url).netloc == origin and url not in targets:
            targets.append(url)
    broken = []
    for url in targets[:MAX_LINKS]:
        try:
            r = s.page.context.request.get(url, timeout=8000, max_redirects=5)
            if r.status >= 400:
                broken.append(f"{r.status} {url}")
        except Exception as ex:
            broken.append(f"unreachable {url} ({str(ex).splitlines()[0][:80]})")
    check("Internal links are not broken", broken, "Links", "major",
          f"{min(len(targets), MAX_LINKS)} same-site link(s) fetched with GET (log-out/delete links skipped)")

    ext = []
    for l in links:
        href = (l["href"] or "").strip()
        if href.lower().startswith(("http://", "https://")):
            url = urldefrag(urljoin(s.url, href))[0]
            if urlparse(url).netloc != origin and url not in ext:
                ext.append(url)
    dead_ext = []
    for url in ext[:MAX_EXTERNAL]:
        try:
            r = s.page.context.request.get(url, timeout=8000, max_redirects=5)
            if r.status >= 400 and r.status not in BOT_BLOCKED:
                dead_ext.append(f"{r.status} {url}")
        except Exception as ex:
            dead_ext.append(f"unreachable {url} ({str(ex).splitlines()[0][:80]})")
    check("External links are not dead", dead_ext, "Links", "minor",
          f"{min(len(ext), MAX_EXTERNAL)} other-site link(s) fetched with GET (401/403/405/429/999 ignored: sites often block bots)")

    dead_buttons, tried = [], 0
    page = s.browser.new_page()
    try:
        s._goto(page, s.url)
        n = page.locator(BUTTON_SEL).count()
        for i in range(n):
            if tried >= MAX_BUTTONS:
                break
            b = page.locator(BUTTON_SEL).nth(i)
            try:
                label = (b.inner_text(timeout=1000) or b.get_attribute("value") or b.get_attribute("aria-label") or f"#{i}").strip()[:40]
                if (b.get_attribute("type") or "").lower() in ("submit", "image", "reset") or not b.is_visible() \
                        or b.is_disabled() or RISKY_LINK.search(label):
                    continue
            except Exception:
                continue
            tried += 1
            if _click_effect(page, b) is False:
                dead_buttons.append(f'"{label}" (no visible effect)')
            s._goto(page, s.url)
    finally:
        page.close()
    check("Non-submit buttons do something when clicked", dead_buttons, "Buttons", "major",
          f"{tried} button(s) clicked on a fresh page load (submit/reset/log-out/delete buttons skipped); effect = navigation, "
          "network request, dialog, popup or any page change")


def _click_effect(page, button):
    """True if clicking changed anything observable, False if nothing happened, None if it could not be clicked."""
    events = []
    on_req = lambda r: events.append("request") if r.resource_type in ("document", "fetch", "xhr") else None
    on_dialog = lambda d: (events.append("dialog"), d.dismiss())
    on_popup = lambda p: events.append("popup")
    page.on("request", on_req)
    page.on("dialog", on_dialog)
    page.on("popup", on_popup)
    before = page.url
    try:
        page.evaluate("() => { window.__wtMut = 0; new MutationObserver(m => window.__wtMut += m.length)"
                      ".observe(document.documentElement, {subtree: true, childList: true, attributes: true, characterData: true}); }")
        button.click(timeout=3000)
        page.wait_for_timeout(700)
        if page.url != before:
            return True
        return bool(events) or page.evaluate("() => window.__wtMut || 0") > 0
    except Exception:
        return None
    finally:
        page.remove_listener("request", on_req)
        page.remove_listener("dialog", on_dialog)
        page.remove_listener("popup", on_popup)
