"""Runs one isolated test session against a web form."""
import json
import re
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlsplit

from playwright.sync_api import sync_playwright

from .cases import field_cases, html_rules, valid_value
from .data import is_email, is_person_name, make_fake
from .elements import run_checks
from .load import run_locust
from .report import inspect as inspect_text
from .spec import load_rules

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "results" / "runs"
LEVELS = ("unit", "functional", "api", "security", "accessibility", "elements", "performance")
ALL_LEVELS = LEVELS + ("ai_cases", "scenario")  # ai_cases is opt-in (needs an AI provider)
LEAK = re.compile(r"Traceback \(most recent call|SQLSTATE|You have an error in your SQL|syntax error at or near|"
                  r"ORA-\d{5}|System\.\w+Exception|at [\w.$]+\([\w.]+\.java:\d+\)")   # "scenario" (plain-English scenarios) runs only when scenarios are supplied
NAV_MS = 30000  # real sites are routinely slower than localhost; 15s was too tight

DISCOVER = r"""() => {
  const q = 'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]):not([type=image]),select,textarea';
  const forms = [...document.forms].sort((a,b) => b.querySelectorAll(q).length - a.querySelectorAll(q).length);
  const form = forms[0] && forms[0].querySelector(q) ? forms[0] : document.body;
  const index = [...document.forms].indexOf(form);
  const esc = CSS.escape, seen = new Set(), fields = [];
  for (const el of form.querySelectorAll(q)) {
    const name = el.name || el.id;
    if (!name || seen.has(name) || el.disabled) continue;
    seen.add(name);
    fields.push({name, tag: el.tagName.toLowerCase(), type: (el.getAttribute('type') || (el.tagName === 'INPUT' ? 'text' : el.tagName.toLowerCase())).toLowerCase(),
      selector: el.name ? `[name="${esc(el.name)}"]` : `#${esc(el.id)}`,
      required: el.required || el.getAttribute('aria-required') === 'true',
      min: el.getAttribute('min'), max: el.getAttribute('max'), minlength: el.getAttribute('minlength'),
      maxlength: el.getAttribute('maxlength'), pattern: el.getAttribute('pattern'),
      options: el.tagName === 'SELECT' ? [...el.options].map(o => o.value) : [],
      label: (el.labels && el.labels.length ? [...el.labels].map(l => l.textContent) : (el.getAttribute('aria-labelledby') || '').split(/\s+/).map(i => (document.getElementById(i) || {}).textContent || '')).join(' ').replace(/\s+/g, ' ').trim(),
      aria: el.getAttribute('aria-label') || '', placeholder: el.getAttribute('placeholder') || '',
      labelled: !!((el.labels && [...el.labels].some(l => l.textContent.trim())) || el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || el.title),
      visible: !!el.getClientRects().length});
  }
  return {index, fields};
}"""
SUBMIT = "button[type=submit], input[type=submit], input[type=image], button:not([type])"
ERROR_UI = "[role=alert], .error, .err, .invalid-feedback, [aria-invalid=true]"


def is_local(url):
    return urlparse(url).hostname in ("127.0.0.1", "localhost", "::1")


def _nav_error(exc, url):
    """Translate Playwright's raw navigation errors into something a tester can act on."""
    msg = str(exc)
    host = urlparse(url).hostname or url
    if "ERR_NAME_NOT_RESOLVED" in msg or "ERR_INTERNET_DISCONNECTED" in msg:
        return f"Could not resolve or reach '{host}'. Check the URL and your network connection."
    if "ERR_CONNECTION_REFUSED" in msg or "ERR_CONNECTION_RESET" in msg or "ERR_CONNECTION_CLOSED" in msg:
        return f"The connection to '{host}' was refused or reset. Is the site running and reachable from here?"
    if "ERR_CERT" in msg or "SSL" in msg.upper():
        return f"'{host}' has an SSL/certificate problem the browser would not bypass."
    if "Timeout" in msg and "exceeded" in msg:
        return (f"'{url}' did not finish loading within {NAV_MS // 1000}s. The site may be slow, or a script on "
                f"the page (analytics, long-polling, ads) may be keeping the connection open indefinitely.")
    return f"Could not load '{url}': {msg.splitlines()[0]}"


def classify(status, ctype, body, baseline_text=""):
    """Server verdict: accept, reject, error, or None when it cannot be told."""
    if status >= 500:
        return "error"
    if status in (401, 403, 404, 405, 408, 429):
        return None  # refused for a reason unrelated to validation
    if status >= 400:
        return "reject"
    if status >= 300:
        return "accept"
    if "json" in ctype:
        try:
            data = json.loads(body)
        except ValueError:
            return None
        if isinstance(data, dict):
            bad = str(data.get("status", "")).lower() in ("error", "fail", "failed", "invalid")
            if bad or data.get("errors") or data.get("error") or data.get("success") is False or data.get("ok") is False:
                return "reject"
        return "accept"
    text = re.sub(r"<(script|style)\b.*?</\1>|<[^>]+>", "\n", body, flags=re.S | re.I)
    old = set(baseline_text.split("\n"))
    new = " ".join(l for l in text.split("\n") if l.strip() and l.strip() not in old).lower()
    if re.search(r"\b(invalid|is required|must be|please enter|error)\b", new):
        return "reject"
    if re.search(r"\b(success|successful|successfully|thank you|thanks)\b", new):
        return "accept"
    return None


class Session:
    def __init__(self, url, srs=None, levels=None, load_users=10, load_seconds=10,
                 p95_ms=1000, load_ms=3000, progress=None, seed=None,
                 scenarios=None, use_ai=False, retries=0, grep=None, use_cache=True):

        if levels is None:   # nothing chosen: all standard levels, or only the scenarios when scenarios were given
            levels = ("scenario",) if scenarios else LEVELS
        self.url, self.srs, self.levels = url, srs, set(levels)
        self.scenarios, self.use_ai, self.grep, self.use_cache = scenarios, bool(use_ai), grep, use_cache
        self.retries = max(0, min(int(retries or 0), 5))
        if "ai_cases" in set(levels or ()):
            self.use_ai = True
        if scenarios:
            self.levels.add("scenario")

        self.users = max(1, min(int(load_users), 50))
        self.seconds = max(1, min(int(load_seconds), 60))
        self.p95_ms, self.load_ms = float(p95_ms), float(load_ms)
        self.log, shown = [], progress or (lambda msg: None)

        def _log(msg):
            self.log.append(f"{time.strftime('%H:%M:%S')} {msg}")
            shown(msg)
        self.progress = _log
        self.id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        self.dir = RUNS / self.id
        self.results, self.perf, self.warnings = [], {}, []
        self.seed = seed if seed is not None else uuid.uuid4().int % 10**8  # reproducible data: pass the same seed
        self.fake = make_fake(self.seed)
        self.request = None
        self.baseline_ok = False

    # -- recording -----------------------------------------------------------
    def add(self, level, title, status, field="", technique="", expected="", actual="",
            severity="major", started=None, screenshot=None, requirement="", inputs=None, outputs=None):
        self.results.append(dict(
            id=f"TC{len(self.results) + 1:03d}", level=level, field=field, title=title, technique=technique,
            expected=expected, actual=actual, status=status, severity=severity if status == "failed" else "",
            ms=round((time.time() - started) * 1000) if started else 0, screenshot=screenshot,
            requirement=requirement, inputs=inputs, outputs=outputs))
        self.progress(f"{status.upper():12} {level:13} {field + ': ' if field else ''}{title}")

    def _outputs(self, actual):
        """What the app sent back for the last UI submission (status, content type, body excerpt)."""
        return {"result": actual, **getattr(self, "exchange", {})}

    def inspect(self, test_id=None, status=None):
        """Readable inputs entered and outputs received for every test (or one id / one status)."""
        return inspect_text(dict(results=self.results), test_id, status)

    def shot(self):
        name = f"TC{len(self.results) + 1:03d}.png"
        try:
            self.page.screenshot(path=str(self.dir / name))
            return name
        except Exception:
            return None

    # -- page helpers ----------------------------------------------------------
    def _goto(self, page, url):
        """Load a page tolerating slow or chatty real-world sites: a clean 'load' event rarely
        fires on them (analytics, long-polling, ads keep connections open), so this waits only
        for the DOM, retries once on a transient failure, then lets the page settle best-effort."""
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=NAV_MS)
        except Exception:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=NAV_MS)
            except Exception as e2:
                raise ValueError(_nav_error(e2, url)) from None
        try:
            page.wait_for_load_state("networkidle", timeout=4000)
        except Exception:
            pass  # best-effort only; a page that never goes idle is not itself a failure

    def open(self):
        self._goto(self.page, self.url)
        return self.page.locator("form").nth(self.form) if self.form >= 0 else self.page.locator("body")

    def set(self, form, field, value):
        """Enter a value the way a user would. False if the control refuses it."""
        el = form.locator(field["selector"]).first
        try:
            if field["type"] in ("checkbox", "radio"):
                el.set_checked(bool(value), timeout=2000) if value or field["type"] == "checkbox" else None
            elif field["tag"] == "select":
                el.select_option(value, timeout=2000)
            elif field["type"] != "file":
                el.fill(value, timeout=2000)
            return True
        except Exception:
            return False

    def values(self, **override):
        out = dict(self.valid)
        out.update(override)
        for f in self.fields:  # a fresh address per submission avoids "already registered"
            if f["name"] not in override and is_email(f, self.rules[f["name"]]):
                out[f["name"]] = self.fake.safe_email()
        return out

    def varying(self):
        """Fields whose value should differ on every load-test request."""
        return {f["name"]: "email" if is_email(f, self.rules[f["name"]]) else "name"
                for f in self.fields
                if is_email(f, self.rules[f["name"]]) or is_person_name(f, self.rules[f["name"]])}

    def submit(self, values):
        """Fill and submit through the UI. Returns (verdict, description)."""
        self.last_inputs, self.exchange = dict(values), {}
        form = self.open()
        refused = [f["name"] for f in self.fields if f["name"] in values and values[f["name"]] is not None
                   and not self.set(form, f, values[f["name"]])]
        if refused:
            return "reject", "control refused the input: " + ", ".join(refused)
        seen = []
        listener = lambda r: seen.append(r) if r.request.resource_type in ("document", "fetch", "xhr") else None
        self.page.on("response", listener)
        before = self.page.locator("body").inner_text()
        try:
            button = form.locator(SUBMIT).first
            if not button.count():
                return None, "no submit control found"
            valid = form.evaluate("f => f.noValidate || f.checkValidity()")
            button.click(timeout=8000)
            end = time.time() + (2.5 if valid else 0.4)
            while time.time() < end and not seen:
                self.page.wait_for_timeout(50)
            if seen:
                self.page.wait_for_timeout(200)
        finally:
            self.page.remove_listener("response", listener)
        if not seen:
            if not valid:
                return "reject", "blocked by browser validation"
            if self.page.locator(ERROR_UI).filter(has_text=re.compile(r"\S")).count():
                return "reject", "blocked by page validation with an error message"
            return None, "no request was sent and no error was shown"
        r = seen[-1]
        post = next((x for x in seen if x.request.method != "GET"), r)
        try:
            body = post.text()
        except Exception:
            body = ""
        ctype = post.headers.get("content-type", "")
        self.exchange = dict(method=post.request.method, url=post.url, status=post.status,
                             content_type=ctype, body=body[:1500])
        verdict = classify(post.status, ctype, body, before)
        if verdict is None and post.status < 400:
            if self.page.locator(ERROR_UI).filter(has_text=re.compile(r"\S")).count():
                verdict = "reject"
        self.last_request = post.request
        return verdict, f"HTTP {post.status} {body[:200] if 'json' in ctype else ''}".strip()

    @staticmethod
    def judge(expect, verdict):
        if verdict is None:
            return "inconclusive"
        return "passed" if verdict == expect else "failed"

    # -- levels ------------------------------------------------------------------
    def discover(self):
        self._goto(self.page, self.url)
        self.page.wait_for_selector("input, select, textarea", state="attached", timeout=10000)
        found = self.page.evaluate(DISCOVER)
        if not found or not found["fields"]:
            raise ValueError("No named form controls were found at this URL")
        self.form, self.fields = found["index"], found["fields"]
        if self.form < 0:
            self.levels &= {"unit", "accessibility", "elements", "performance", "scenario"}
            self.warnings.append("The controls are not inside a <form> (for example a script-driven wizard), so "
                                 "submission, server and security tests were skipped")
        hidden = [f["name"] for f in self.fields if not f["visible"]]
        if hidden:
            self.warnings.append("Hidden or later-step controls are not exercised: " + ", ".join(hidden))
        self.fields = [f for f in self.fields if f["visible"]]
        names = [f["name"] for f in self.fields]
        spec = load_rules(self.srs, names) if self.srs else {}
        if self.srs and not spec:
            raise ValueError("The requirements file describes none of the form's fields: " + ", ".join(names))
        self.rules, self.source = {}, {}
        for f in self.fields:
            if self.srs and f["name"] not in spec:
                self.warnings.append(f"'{f['name']}' is not in the requirements; HTML constraints used")
            declared = html_rules(f)
            self.rules[f["name"]] = {**declared, **spec.get(f["name"], {})}
            self.source[f["name"]] = "SRS" if f["name"] in spec else "HTML"
        self.valid = {f["name"]: valid_value(f, self.rules[f["name"]], self.fake) for f in self.fields}
        missing = [n for n, v in self.valid.items() if v is None]
        if missing:
            self.warnings.append("No valid sample value could be built for: " + ", ".join(missing))

    def baseline(self):
        t = time.time()
        self.last_request = None
        verdict, actual = self.submit(self.values())
        self.baseline_ok = verdict == "accept"
        req = self.last_request
        if req:
            ctype = req.headers.get("content-type", "")
            self.request = (req.method, req.url, ctype, req.post_data)
        if "functional" in self.levels:
            self.add("functional", "Fully valid submission is accepted", self.judge("accept", verdict),
                     technique="Positive path", expected="accept", actual=actual, severity="critical",
                     started=t, screenshot=None if verdict == "accept" else self.shot(),
                     inputs=self.last_inputs, outputs=self._outputs(actual))
        if not self.baseline_ok:
            self.warnings.append("The valid baseline was not accepted, so rejections cannot be attributed to the "
                                 "field under test. Those results are reported as inconclusive.")

    def unit(self):
        form = self.open()
        for f in self.fields:
            for technique, title, value, expect in field_cases(f, self.rules[f["name"]]):
                t = time.time()
                try:
                    el = form.locator(f["selector"]).first
                    if f["type"] == "checkbox":
                        el.set_checked(False)
                    elif f["tag"] != "select" and f["type"] != "radio":
                        el.fill("")
                    accepted = self.set(form, f, value)
                    if accepted:
                        accepted = el.evaluate("(e, v) => e.validity.valid && (typeof v !== 'string' || e.value === v)", value)
                    verdict = "accept" if accepted else "reject"
                    msg = el.evaluate("e => e.validationMessage")
                    status = self.judge(expect, verdict)
                    self.add("unit", title, status, f["name"], technique, expect,
                             f"browser would {verdict}", "minor" if expect == "reject" else "major", t,
                             screenshot=self.shot() if status == "failed" else None,  # the form as the user saw it
                             requirement=self.source[f["name"]],
                             inputs={f["name"]: value},
                             outputs={"browser_verdict": verdict, "validation_message": msg})
                except Exception as e:
                    # One stale or flaky control should not cost every remaining case its result.
                    self.add("unit", title, "error", f["name"], technique, expect, str(e).splitlines()[0][:200],
                             started=t, requirement=self.source[f["name"]])

    def functional(self):
        cases = [("Empty form is not submitted", "", {f["name"]: False if f["type"] == "checkbox" else "" for f in self.fields
                  if f["tag"] != "select" and f["type"] != "radio"})] if any(r.get("required") for r in self.rules.values()) else []
        for f in self.fields:
            if self.rules[f["name"]].get("required") and f["type"] != "radio":
                blank = False if f["type"] == "checkbox" else ""
                cases.append(("Submission without this required field is stopped", f["name"], {f["name"]: blank}))
        for title, field, override in cases:
            t = time.time()
            try:
                verdict, actual = self.submit(self.values(**override))
                status = self.judge("reject", verdict)
                if status == "passed" and not self.baseline_ok:
                    status = "inconclusive"
                self.add("functional", title, status, field, "Required", "reject", actual, "major", t,
                         self.shot() if status == "failed" else None, self.source.get(field, ""),
                         inputs=self.last_inputs, outputs=self._outputs(actual))
            except Exception as e:
                self.add("functional", title, "error", field, "Required", "reject", str(e).splitlines()[0][:200],
                         started=t, requirement=self.source.get(field, ""))

    def send(self, payload):
        method, url, ctype, _ = self.request
        kw = {"max_redirects": 0, "timeout": NAV_MS, "method": method}
        if method == "GET":
            url = url.split("?")[0] + "?" + urlencode(payload)
        elif "json" in ctype:
            kw["data"] = payload
        elif "multipart" in ctype:
            kw["multipart"] = payload
        else:
            kw["form"] = payload
        r = self.page.context.request.fetch(url, **kw)
        return r.status, r.headers.get("content-type", ""), r.text()

    def payload(self, **override):
        """Real submission shape (hidden fields and tokens included) with the given values."""
        method, url, ctype, data = self.request
        if method == "GET":
            base = dict(parse_qsl(urlparse(url).query, keep_blank_values=True))
        elif "json" in ctype:
            base = json.loads(data or "{}")
        elif "urlencoded" in ctype:
            base = dict(parse_qsl(data or "", keep_blank_values=True))
        else:
            base = {}
        for k, v in self.values(**override).items():
            if v is True:
                base.setdefault(k, "on")
            elif v is False:
                base.pop(k, None)
            elif v is not None:
                base[k] = v
        return base

    def api_case(self, level, title, field, value, expect, technique, severity):
        t = time.time()
        sent = None
        try:
            sent = self.payload(**{field: value})
            status, ctype, body = self.send(sent)
        except Exception as e:
            return self.add(level, title, "inconclusive", field, technique, expect, f"request failed: {e}"[:200],
                            started=t, inputs=sent, outputs={"error": str(e)[:300]})
        if expect == "safe handling":
            reflected = value.startswith("<") and value in body and "html" in ctype
            leaked = bool(LEAK.search(body))
            result = "failed" if status >= 500 or reflected or leaked else "passed"
            actual = (f"HTTP {status}" + (", payload reflected unescaped" if reflected else "")
                      + (", internal error details leaked in the response" if leaked else ""))
        else:
            verdict = classify(status, ctype, body, self.page_text)
            result = self.judge(expect, verdict)
            if expect == "reject" and result == "passed" and not self.baseline_ok:
                result = "inconclusive"
            actual = f"HTTP {status} {body[:200] if 'json' in ctype else ''}".strip()
            if verdict == "error":
                severity = "critical"
        self.add(level, title, result, field, technique, expect, actual, severity, t,
                 requirement=self.source.get(field, ""), inputs=sent,
                 outputs=dict(status=status, content_type=ctype, body=body[:1500]))

    def api(self):
        for f in self.fields:
            for technique, title, value, expect in field_cases(f, self.rules[f["name"]]):
                self.api_case("api", title, f["name"], value, expect, technique,
                              "critical" if expect == "reject" else "major")

    def security(self):
        probes = [("script injection is not reflected", "<script>alert('wt')</script>"),
                  ("SQL metacharacters cause no server error", "' OR '1'='1' --"),
                  ("10,000 character input causes no server error", "a" * 10000)]
        for f in self.fields:
            if f["tag"] != "select" and f["type"] not in ("checkbox", "radio", "file", "number", "date"):
                for title, value in probes:
                    self.api_case("security", title, f["name"], value, "safe handling", "Robustness", "critical")

    def accessibility(self):
        for f in self.fields:
            self.add("accessibility", "Control has an accessible name (WCAG 4.1.2)",
                     "passed" if f["labelled"] else "failed", f["name"], "Static check", "label or aria-label",
                     "labelled" if f["labelled"] else "no label", "minor",
                     inputs={"control": f["name"], "type": f["type"]},
                     outputs={"accessible_name_found": bool(f["labelled"])})

    def elements(self):
        """Page-element checks beyond the form fields (see elements.py)."""
        run_checks(self)

    def scenario(self):
        """Plain-English scenarios (see scenario.py), optionally with AI help."""
        from . import scenario as plain
        plain.run_scenarios(self)

    def ai_cases(self):
        """AI-proposed edge-case inputs, judged by the rules, not by the AI (see ai_cases.py)."""
        from . import ai_cases
        ai_cases.run(self)

    def read_only(self, action):
        """Open the page and read the form without running any tests; returns action(self).
        Used to show what the tool sees (--observe) and to write starter scenarios (--gen-scenarios)."""
        if urlparse(self.url).scheme not in ("http", "https"):
            raise ValueError("The URL must start with http:// or https://")
        with sync_playwright() as p:
            self.browser = p.chromium.launch()
            try:
                self.page = self.browser.new_page()
                self.discover()
                return action(self)
            finally:
                self.browser.close()

    def performance(self):

        samples = []
        for _ in range(3):
            page = self.browser.new_page()  # fresh context: cold cache
            try:
                self._goto(page, self.url)
                samples.append(page.evaluate("""() => { const n = performance.getEntriesByType('navigation')[0];
                    return {ttfb: n.responseStart, load: n.loadEventEnd || n.duration}; }"""))
            except Exception:
                pass  # a single slow cold load should not cancel the whole level
            finally:
                page.close()
        if not samples:
            self.warnings.append("Page load timing was skipped: the page did not finish loading in any of 3 attempts")
        else:
            mid = {k: round(sorted(s[k] for s in samples)[len(samples) // 2]) for k in ("ttfb", "load")}
            self.perf["page"] = mid
            self.add("performance", f"Median page load within {self.load_ms:.0f} ms ({len(samples)} cold load(s))",
                     "passed" if mid["load"] <= self.load_ms else "failed", technique="Page timing",
                     expected=f"<= {self.load_ms:.0f} ms", actual=f"load {mid['load']} ms, TTFB {mid['ttfb']} ms")
        if not self.request:
            self.warnings.append("No submission request was observed, so the load test was skipped")
            return
        method, url, ctype, _ = self.request
        parts = urlsplit(url)
        cfg = dict(host=f"{parts.scheme}://{parts.netloc}", path=parts.path or "/", method=method,
                   send_as="params" if method == "GET" else "json" if "json" in ctype else "data",
                   payload=self.payload(), vary=self.varying(),
                   cookies={c["name"]: c["value"] for c in self.page.context.cookies(url)})
        self.progress(f"Load test (Locust): {self.users} users for {self.seconds}s")
        try:
            load = run_locust(cfg, self.users, self.seconds, self.dir)
        except Exception as e:
            self.warnings.append("The load test could not run: " + str(e).splitlines()[0][:200])
            return
        if not load["requests"]:
            self.warnings.append("The load test sent no requests")
            return
        self.perf["load"] = load
        self.add("performance", f"95th percentile latency within {self.p95_ms:.0f} ms under {self.users} users",
                 "passed" if load["p95"] <= self.p95_ms else "failed", technique="Load",
                 expected=f"<= {self.p95_ms:.0f} ms", actual=f"p95 {load['p95']} ms")
        errors = load["error_pct"]
        status = "inconclusive" if not self.baseline_ok else "passed" if errors <= 1 else "failed"
        self.add("performance", "Error rate under load at most 1%", status, technique="Load",
                 expected="<= 1%", actual=f"{errors:.1f}% of {load['requests']} requests")

    # -- run -----------------------------------------------------------------------
    def run(self):
        started = time.time()
        if urlparse(self.url).scheme not in ("http", "https"):
            raise ValueError("The URL must start with http:// or https://")
        self.dir.mkdir(parents=True)
        self.progress(f"Run {self.id} against {self.url} (data seed {self.seed}, levels: {', '.join(l for l in ALL_LEVELS if l in self.levels)})")
        try:
            with sync_playwright() as p:
                self.browser = p.chromium.launch()
                try:
                    self.page = self.browser.new_page()
                    self.progress("Reading the form")
                    self.discover()
                    self.page_text = self.page.locator("body").inner_text()
                    if self.form >= 0:
                        self.baseline()
                    for level in ALL_LEVELS:
                        if level not in self.levels:
                            continue
                        if level in ("api", "security", "ai_cases") and not self.request:
                            self.warnings.append(f"{level} tests skipped: the form sent no request to replay")
                            continue
                        self.progress(f"--- {level} ---")
                        try:
                            getattr(self, level)()
                        except Exception as e:
                            self.add(level, "Level aborted", "error", actual=str(e).splitlines()[0][:300])
                finally:
                    self.browser.close()
        except Exception:
            # Nothing useful was produced (e.g. the page never loaded): don't leave an
            # empty, nameless folder behind every time a site is slow or unreachable.
            if self.dir.is_dir() and not any(self.dir.iterdir()):
                self.dir.rmdir()
            raise
        count = lambda s: sum(r["status"] == s for r in self.results)
        report = dict(
            id=self.id, url=self.url, mode="SRS-based" if self.srs else "Black-box",
            srs=Path(self.srs).name if self.srs else None, started=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started)),
            duration_s=round(time.time() - started, 1),
            summary={"total": len(self.results), **{s: count(s) for s in ("passed", "failed", "inconclusive", "error")}},
            fields=[{"name": f["name"], "type": f["type"], "source": self.source[f["name"]],
                     "rules": self.rules[f["name"]]} for f in self.fields],
            performance=self.perf, warnings=self.warnings, results=self.results, data_seed=self.seed,
            levels=[l for l in ALL_LEVELS if l in self.levels])
        try:
            from . import history, insights
            if self.use_ai and (report["summary"]["failed"] or report["summary"]["error"] or report["summary"]["inconclusive"]):
                self.progress("Analysing the results (bug detection and observations)")
            report["insights"] = insights.analyze(report, history.previous(RUNS, report), self.use_ai)
        except Exception as ex:
            self.progress("Could not analyse the results: " + str(ex).splitlines()[0][:200])
        (self.dir / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
        try:   # archival extras: a failure here must never lose the results
            for w in self.warnings:
                self.progress("NOTE: " + w)
            self.progress("Finished: " + ", ".join(f"{k} {v}" for k, v in report["summary"].items()))
            (self.dir / "run.log").write_text("\n".join(self.log) + "\n", encoding="utf-8")
            (self.dir / "tests_io.txt").write_text(inspect_text(report), encoding="utf-8")
            from .dashboard import build
            (self.dir / "dashboard.html").write_text(build(report, self.dir, RUNS), encoding="utf-8")
        except Exception as ex:
            self.progress("Could not save log or dashboard: " + str(ex).splitlines()[0][:200])
        return report
