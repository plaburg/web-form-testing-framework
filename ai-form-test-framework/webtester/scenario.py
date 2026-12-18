"""Plain-English form scenarios, run deterministically in the same browser session as the other levels.

    Scenario: Valid registration is accepted
      Severity: critical
      open the form
      fill "Full Name" with {valid}
      fill "Age" with 30
      click "Create Account"
      expect the response is accepted
      expect the page shows "Registration successful"

Steps (case-insensitive; "I", Given/When/Then/And are ignored; values may be "quoted", {tokens} or bare):
  open the form | open "/path"            fill|type|enter "Field" with VALUE     type VALUE in "Field"
  clear "Field"                           select "Option" from "Field"           check|uncheck "Field"
  click "Button"                          submit the form                        wait 2 seconds
  expect the page shows|does not show "text"      expect no error message | expect an error message ["text"]
  expect "Field" is valid|invalid                 expect "Field" has value "x"
  expect the response is accepted|rejected        expect the response status is 200
  expect the url|title contains|is "text"         expect that <anything else>  -> needs --ai, else "inconclusive"
Data tokens: {valid} (a value the field's rules accept), {email} {name} {phone} {password} {number} {text} {date}.
Fields and buttons are found by what people call them (label, placeholder, name, visible text), see locate.py.
Structure (see load_text): Background: (shared first steps), Scenario Outline: + Examples: table with <column> values,
Tags: / @tags and Severity:.  Run with  --grep smoke  to pick scenarios, --retries N to re-run failures.

Without --ai an unrecognised step is an error and an unjudgeable expectation is inconclusive, never a pass."""
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

from . import ai, locate
from .cases import html_rules, valid_value
from .data import person_name
from .engine import DISCOVER, ERROR_UI, SUBMIT, classify

BTN = "button, input[type=submit], input[type=button], input[type=image], [role=button], a[href]"
BTN_JS = """els => els.map((e, i) => ({i, text: (e.innerText || e.value || e.getAttribute('aria-label') || e.title || '').trim(),
  type: (e.getAttribute('type') || (e.tagName === 'BUTTON' ? 'submit' : '')).toLowerCase(),
  visible: !!e.getClientRects().length}))"""
SUBMIT_WORDS = {"submit", "send", "register", "sign up", "signup", "save", "create", "create account", "ok",
                "continue", "next", "go", "log in", "login", "sign in", "join", "apply", "done", "confirm"}
SECRET = re.compile(r"pass(word)?|secret|token|\bpin\b|cvv", re.I)
SEVERITIES = ("critical", "major", "minor")
SUFFIXES = (".txt", ".scenario", ".feature")


def q(name):
    return f'"(?P<{name}>[^"]*)"'


THE = r"(?:the\s+)?"
FIELD = r"(?:\s+(?:field|box|input))?"
ACTIONS = [
    ("open", rf"^(?:open|go\s+to|goto|visit|navigate\s+to|reload)(?:\s+{THE}(?:form|page|site|app))?(?:\s+{q('url')})?$"),
    ("fill", rf"^(?:fill(?:\s+in)?|type|enter|set)\s+{THE}{q('target')}{FIELD}\s+(?:with|as|to|=)\s+(?P<value>.+)$"),
    ("fill", rf"^(?:type|enter)\s+(?P<value>.+?)\s+(?:in|into)\s+{THE}{q('target')}{FIELD}$"),
    ("clear", rf"^clear\s+{THE}{q('target')}{FIELD}$"),
    ("select", rf"^select\s+{q('option')}\s+(?:from|in)\s+{THE}{q('target')}(?:\s+(?:list|dropdown|menu|field))?$"),
    ("select", rf"^select\s+{THE}{q('target')}(?:\s+(?:list|dropdown|menu|field))?\s+(?:as|with|to)\s+{q('option')}$"),
    ("check", rf"^(?:check|tick)\s+{THE}{q('target')}(?:\s+(?:box|checkbox|option))?$"),
    ("uncheck", rf"^(?:uncheck|untick)\s+{THE}{q('target')}(?:\s+(?:box|checkbox|option))?$"),
    ("click", rf"^(?:click|press|tap|hit)(?:\s+on)?\s+{THE}{q('target')}(?:\s+(?:button|link))?$"),
    ("submit", r"^submit(?:\s+the\s+form)?$"),
    ("wait", r"^wait(?:\s+for)?\s+(?P<secs>\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)?$"),
    ("text_present", rf"^see\s+{q('t')}$"),
    ("text_absent", rf"^(?:do\s+not|don't|dont)\s+see\s+{q('t')}$"),
]
EXPECTS = [
    ("text_absent", rf"^{THE}page\s+(?:does\s*n[o']?t|doesn't|do\s+not|never|should\s+not)\s+(?:show|contain|have|display|say)\s+{q('t')}$"),
    ("text_present", rf"^{THE}page\s+(?:shows?|contains?|has|displays?|says?)\s+{q('t')}$"),
    ("no_error", r"^no\s+errors?(?:\s+messages?)?(?:\s+(?:is|are)\s+(?:shown|displayed|visible))?$"),
    ("error", rf"^(?:an?\s+)?errors?(?:\s+messages?)?(?:\s+(?:is\s+)?(?:shown|displayed|visible))?"
              rf"(?:\s+(?:containing|mentioning|saying|that\s+says|with|shows?)\s+{q('t')})?$"),
    ("field_valid", rf"^{THE}{q('target')}{FIELD}\s+(?:is|to\s+be|should\s+be)\s+(?P<state>invalid|rejected|valid|accepted)$"),
    ("field_value", rf"^{THE}{q('target')}{FIELD}\s+(?:has|shows|contains)\s+(?:the\s+)?value\s+{q('t')}$"),
    ("verdict", r"^(?:the\s+)?(?:response|request|submission|server|form)\s+(?:is|was|to\s+be|should\s+be|gets?)?\s*"
                r"(?P<v>accepted|successful|ok|rejected|refused|blocked|not\s+accepted)$"),
    ("status", r"^(?:the\s+)?(?:response\s+)?status(?:\s+code)?\s*(?:is|=|:)?\s*(?P<code>\d{3})$"),
    ("url", rf"^{THE}(?:url|address)\s+(?P<how>contains|is|ends\s+with)\s+{q('t')}$"),
    ("title", rf"^{THE}(?:page\s+)?title\s+(?P<how>contains|is)\s+{q('t')}$"),
]
EXPECT_PREFIX = re.compile(r"^(?:expect(?:\s+that)?|verify(?:\s+that)?|assert(?:\s+that)?|should)\s+(?P<rest>.+)$", re.I)
LEAD = re.compile(r"^(?:(?:given|when|then|and|but|also)\s+)?(?:i\s+)?", re.I)


class Fail(Exception):
    """The site did not do what the step expected."""


class Inconclusive(Exception):
    """The step could not be judged (never counted as a pass)."""


class Authoring(Exception):
    """The scenario itself is wrong or not understood."""


class Step:
    def __init__(self, kind, args, text, line):
        self.kind, self.args, self.text, self.line = kind, args, text, line


class Scenario:
    def __init__(self, name, source, line):
        self.name, self.source, self.line, self.severity, self.steps = name, source, line, "major", []
        self.tags, self.outline, self.table, self.pre = set(), False, [], []


def parse_step(text, line=0):
    t = text.strip().replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
    t = re.sub(r"^(?:\d+[.)]|[-*])\s+", "", t)
    body = LEAD.sub("", t, count=1).strip().rstrip(".")
    m = EXPECT_PREFIX.match(body)
    if m:
        rest = m.group("rest").strip()
        for kind, pattern in EXPECTS:
            hit = re.match(pattern, rest, re.I)
            if hit:
                return Step(kind, hit.groupdict(), text.strip(), line)
        return Step("ai_assert", {"statement": rest}, text.strip(), line)
    for kind, pattern in ACTIONS:
        hit = re.match(pattern, body, re.I)
        if hit:
            return Step(kind, hit.groupdict(), text.strip(), line)
    return Step("free", {"sentence": body}, text.strip(), line)


def _cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def load_text(text, source="scenario"):
    """Scenarios and problems from scenario text. Besides plain scenarios it understands (CodeceptJS / Gherkin style):
         Background:                steps run at the start of every scenario that follows it
         Scenario Outline: ...      with  Examples:  and a  | col | col |  table; <col> in a step takes each row's value
         Tags: smoke, signup        or a line of @smoke @signup before Scenario:   (select them with --grep)"""
    out, problems, cur, background, pending, in_examples = [], [], None, None, set(), False
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith(("#", "//")):
            continue
        head = re.match(r"^scenario(?:\s+(outline|template))?\s*:\s*(.+)$", line, re.I)
        sev = re.match(r"^severity\s*:\s*(\w+)$", line, re.I)
        tags = re.match(r"^tags?\s*:\s*(.+)$", line, re.I)
        if line.startswith("@") and all(w.startswith("@") for w in line.split()):
            pending |= {w[1:].lower() for w in line.split()}
        elif head:
            cur = Scenario(head.group(2).strip(), source, n)
            cur.outline, cur.tags, pending, in_examples = bool(head.group(1)), set(pending), set(), False
            cur.pre = background.steps if background else []
            out.append(cur)
        elif re.match(r"^background\s*:", line, re.I):
            cur = background = Scenario("Background", source, n)
            in_examples = False
        elif cur is None:
            problems.append((f"{source}:{n}", f'step outside a scenario: "{line}" (start with "Scenario: name")'))
        elif re.match(r"^examples?\s*:", line, re.I):
            if not cur.outline:
                problems.append((f"{source}:{n}", "Examples belong under a Scenario Outline"))
            in_examples = True
        elif in_examples:
            if line.startswith("|") and line.endswith("|"):
                cur.table.append((n, _cells(line)))
            else:
                problems.append((f"{source}:{n}", f'expected an Examples row like "| value | value |", got "{line}"'))
        elif tags:
            cur.tags |= {w.strip().lstrip("@").lower() for w in re.split(r"[,\s]+", tags.group(1)) if w.strip()}
        elif sev:
            level = sev.group(1).lower()
            if level in SEVERITIES:
                cur.severity = level
            else:
                problems.append((f"{source}:{n}", f"severity must be one of {', '.join(SEVERITIES)}"))
        else:
            cur.steps.append(parse_step(line, n))
    return _expand_outlines(out, problems, source)


def _expand_outlines(scenarios, problems, source):
    final = []
    for sc in scenarios:
        steps = list(sc.pre) + sc.steps
        if not sc.outline:
            sc.steps = steps
            final.append(sc)
            continue
        if len(sc.table) < 2:
            problems.append((f"{source}:{sc.line}", f'Scenario Outline "{sc.name}" needs Examples: a header row and at least one data row'))
            continue
        header = sc.table[0][1]
        for k, (ln, cells) in enumerate(sc.table[1:], 1):
            if len(cells) != len(header):
                problems.append((f"{source}:{ln}", f"this Examples row has {len(cells)} value(s) but the header has {len(header)}"))
                continue
            row = dict(zip(header, cells))
            sub = lambda t: re.sub(r"<([^<>]+)>", lambda m: row.get(m.group(1).strip(), m.group(0)), t)
            new = Scenario(f'{sc.name} (example {k}: {" | ".join(cells)[:60]})', source, ln)
            new.severity, new.tags = sc.severity, set(sc.tags)
            new.steps = [parse_step(sub(st.text), st.line) for st in steps]
            final.append(new)
    return final, problems


def select(scenarios, grep):
    """Keep scenarios whose name or tag contains any of the comma-separated --grep words ("@smoke" means the tag)."""
    wants = [w.strip().lower().lstrip("@") for w in str(grep or "").split(",") if w.strip()]
    if not wants:
        return scenarios
    return [s for s in scenarios if any(w in s.name.lower() or w in s.tags for w in wants)]


def load_all(paths):
    """Scenarios and problems from a file, a folder (recursive), inline text, or a list of those."""
    items = paths if isinstance(paths, (list, tuple)) else [paths]
    files, inline = [], []
    for p in items:
        if isinstance(p, str) and "\n" in p:
            inline.append(p)
            continue
        p = Path(p)
        files += sorted(f for f in p.rglob("*") if f.suffix.lower() in SUFFIXES) if p.is_dir() else [p]
    scenarios, problems = [], []
    for k, text in enumerate(inline, 1):
        sc, pr = load_text(text, "inline" if len(inline) == 1 else f"inline{k}")
        scenarios += sc
        problems += pr
    for f in files:
        try:
            sc, pr = load_text(f.read_text(encoding="utf-8"), f.name)
        except OSError as e:
            sc, pr = [], [(f.name, f"cannot read the scenario file: {e}")]
        scenarios += sc
        problems += pr
    return scenarios, problems


def _squash(t):
    return " ".join(str(t).split())


class Runner:
    def __init__(self, s):
        self.s, self.page = s, s.page
        self.use_ai = bool(getattr(s, "use_ai", False)) and ai.provider() != "none"
        self.form_index = s.form
        self.start_state()

    def start_state(self):
        self.exchange, self.verdict, self.refused, self.healed = {}, None, set(), []

    def start(self):
        self.start_state()
        try:
            self.s._goto(self.page, self.s.url)
        except ValueError as e:
            raise Fail(str(e))

    # ---- finding things ---------------------------------------------------------------------------
    def _fields(self):
        found = self.page.evaluate(DISCOVER)
        self.form_index = found["index"]
        return [f for f in found["fields"] if f["visible"]]

    def _form(self):
        return self.page.locator("form").nth(self.form_index) if self.form_index >= 0 else self.page.locator("body")

    def _note(self, phrase, shown, how, healed):
        if healed:
            self.healed.append(f'"{phrase}" -> "{shown}" ({how})')

    def _find_field(self, phrase, want=lambda f: True):
        fields = [f for f in self._fields() if want(f)]
        cands = [dict(ref=f, texts=[("label", f.get("label")), ("aria", f.get("aria")),
                                    ("placeholder", f.get("placeholder")), ("name", f["name"])]) for f in fields]
        try:
            cand, how, healed = locate.resolve(phrase, cands)
        except locate.NoMatch as e:
            cand = self._ai_pick(phrase, cands, "form field")
            if not cand:
                raise Fail(str(e) if cands else f'no suitable field on the page for "{phrase}"')
            how, healed = "ai", True
        except locate.Ambiguous as e:
            raise Fail(str(e))
        shown = locate.display(cand)
        self._note(phrase, shown, how, healed)
        return cand["ref"], shown, how

    def _ai_pick(self, phrase, cands, kind):
        if not (self.use_ai and cands):
            return None
        i = ai.pick(phrase, [locate.display(c) for c in cands], kind)
        return cands[i] if i is not None else None

    def _find_button(self, phrase):
        self._fields()
        scopes = [self._form(), self.page] if self.form_index >= 0 else [self.page]
        every, last = [], None
        for n, scope in enumerate(scopes):
            loc = scope.locator(BTN)
            data = [d for d in loc.evaluate_all(BTN_JS) if d["visible"]]
            cands = [dict(ref=d, texts=[("text", d["text"])], loc=loc) for d in data]
            every += cands
            try:
                cand, how, healed = locate.resolve(phrase, cands)
                self._note(phrase, locate.display(cand), how, healed)
                return cand["loc"].nth(cand["ref"]["i"]), cand["ref"], locate.display(cand), how
            except locate.Ambiguous as e:
                raise Fail(str(e))
            except locate.NoMatch as e:
                last = e
            if n == 0 and self.form_index >= 0 and locate.norm(phrase) in SUBMIT_WORDS:
                subs = [c for c in cands if c["ref"]["type"] in ("submit", "image")]
                if len(subs) == 1:
                    c = subs[0]
                    self._note(phrase, locate.display(c), "submit control (synonym)", True)
                    return c["loc"].nth(c["ref"]["i"]), c["ref"], locate.display(c), "submit control (synonym)"
        c = self._ai_pick(phrase, every, "button or link")
        if c:
            self._note(phrase, locate.display(c), "ai", True)
            return c["loc"].nth(c["ref"]["i"]), c["ref"], locate.display(c), "ai"
        raise Fail(str(last))

    # ---- values -----------------------------------------------------------------------------------
    def _valid_for(self, field):
        if field is None:
            raise Authoring("{valid} can only be used when filling a field")
        rules = self.s.rules.get(field["name"]) or html_rules(field)
        is_pw = field.get("type") == "password"
        if is_pw and getattr(self, "_pw_value", None) is not None:
            return self._pw_value  # a confirm-password field must match the first password
        v = valid_value(field, rules, self.s.fake)
        if v is None:
            raise Fail(f'no valid value could be built for "{field["name"]}"')
        if is_pw:
            self._pw_value = v
        return v

    def _expand(self, raw, field=None):
        raw = raw.strip()
        if len(raw) >= 2 and raw[0] == raw[-1] == '"':
            raw = raw[1:-1]
        fake = self.s.fake
        if raw.strip().lower() == "{valid}":
            return self._valid_for(field)

        def one(m):
            k = " ".join(m.group(1).lower().split())
            table = {"email": fake.safe_email, "name": lambda: person_name(fake), "full name": lambda: person_name(fake),
                     "phone": lambda: fake.numerify("9#########"), "number": lambda: str(fake.random_int(1, 99)),
                     "password": lambda: fake.password(length=12, special_chars=False), "text": fake.word,
                     "date": lambda: "2000-01-15"}
            if k == "valid":
                return str(self._valid_for(field))
            if k not in table:
                raise Authoring(f"unknown data token {{{k}}}; use valid, email, name, phone, password, number, text or date")
            return str(table[k]())
        return re.sub(r"\{([A-Za-z ]+)\}", one, raw)

    # ---- actions ----------------------------------------------------------------------------------
    def do_open(self, st):
        base = self.s.url
        self._pw_value = None
        target = urljoin(base, st.args.get("url") or base)
        if urlparse(target).netloc != urlparse(base).netloc:
            raise Fail("scenarios may only open pages of the site under test")
        try:
            self.s._goto(self.page, target)
        except ValueError as e:
            raise Fail(str(e))
        self.exchange, self.verdict = {}, None
        return target

    def _enter(self, phrase, value_raw):
        f, shown, how = self._find_field(phrase, lambda f: f["type"] != "file")
        value = self._expand(value_raw, f)
        secret = f["type"] == "password" or SECRET.search(f["name"] + " " + phrase)
        if not self.s.set(self._form(), f, value if isinstance(value, bool) else str(value)):
            self.refused.add(f["name"])
            return f'{shown}: the control refused this input (counts as rejected)  [{how}]'
        self.refused.discard(f["name"])
        return f'{shown} = {"****" if secret else repr(value)}  [{how}]'

    def do_fill(self, st):
        return self._enter(st.args["target"], st.args["value"])

    def do_clear(self, st):
        return self._enter(st.args["target"], '""')

    def do_select(self, st):
        f, shown, how = self._find_field(st.args["target"], lambda f: f["tag"] == "select")
        el, opt = self._form().locator(f["selector"]).first, st.args["option"]
        for kw in ("label", "value"):
            try:
                el.select_option(**{kw: opt}, timeout=2000)
                return f'{shown} = {opt!r}  [{how}]'
            except Exception:
                continue
        raise Fail(f'"{opt}" is not an option of "{shown}"; options: {", ".join(map(repr, f["options"][:8]))}')

    def _tick(self, st, state):
        f, shown, how = self._find_field(st.args["target"], lambda f: f["type"] in ("checkbox", "radio"))
        try:
            self._form().locator(f["selector"]).first.set_checked(state, timeout=2000)
        except Exception as e:
            raise Fail(f'could not {"check" if state else "uncheck"} "{shown}": {str(e).splitlines()[0][:120]}')
        return f'{shown} {"checked" if state else "unchecked"}  [{how}]'

    def do_check(self, st):
        return self._tick(st, True)

    def do_uncheck(self, st):
        return self._tick(st, False)

    def do_wait(self, st):
        secs = min(float(st.args["secs"]), 30)
        self.page.wait_for_timeout(int(secs * 1000))
        return f"{secs:g}s"

    def do_click(self, st):
        el, info, shown, how = self._find_button(st.args["target"])
        return self._press(el, info["type"] in ("submit", "image"), f'{shown!r} [{how}]')

    def do_submit(self, st):
        self._fields()
        form = self._form()
        if not form.locator(SUBMIT).count():
            raise Fail("no submit control was found")
        return self._press(form.locator(SUBMIT).first, True, "the form")

    def _error_texts(self):
        shown = [t.strip() for t in self.page.locator(ERROR_UI).all_inner_texts() if t.strip()]
        try:
            shown += self._form().evaluate("f => [...(f.elements || [])].map(e => e.validationMessage).filter(Boolean)")
        except Exception:
            pass
        return shown

    def _press(self, el, submit_like, shown):
        form = self._form()
        seen = []
        listener = lambda r: seen.append(r) if r.request.resource_type in ("document", "fetch", "xhr") else None
        self.page.on("response", listener)
        before = self.page.locator("body").inner_text()
        valid = True
        try:
            if submit_like and self.form_index >= 0:
                valid = form.evaluate("f => f.noValidate || f.checkValidity()")
            el.click(timeout=8000)
            end = time.time() + (2.5 if valid else 0.4)
            while time.time() < end and not seen:
                self.page.wait_for_timeout(50)
            if seen:
                self.page.wait_for_timeout(250)
        finally:
            self.page.remove_listener("response", listener)
        self.exchange, self.verdict = {}, None
        if seen:
            site = urlparse(self.s.url).netloc
            mine = [x for x in seen if urlparse(x.url).netloc == site] or seen  # ignore analytics/third-party calls
            post = next((x for x in mine if x.request.method != "GET"), mine[-1])
            try:
                body = post.text()
            except Exception:
                body = ""
            ctype = post.headers.get("content-type", "")
            self.exchange = dict(method=post.request.method, url=post.url, status=post.status,
                                 content_type=ctype, body=body[:1500])
            self.verdict = classify(post.status, ctype, body, before)
            if self.verdict is None and post.status < 400 and self._error_texts():
                self.verdict = "reject"
            return f"clicked {shown} -> HTTP {post.status}"
        if not valid:
            self.verdict = "reject"
            return f"clicked {shown} -> blocked by browser validation"
        if self._error_texts():
            self.verdict = "reject"
            return f"clicked {shown} -> blocked by page validation"
        return f"clicked {shown} -> no request was sent"

    # ---- expectations -----------------------------------------------------------------------------
    def _wait_for(self, check, ms=2500):
        end = time.time() + ms / 1000
        while True:
            if check():
                return True
            if time.time() >= end:
                return False
            self.page.wait_for_timeout(150)

    def _body(self):
        return _squash(self.page.locator("body").inner_text())

    def do_text_present(self, st):
        want = _squash(st.args["t"]).lower()
        if not self._wait_for(lambda: want in self._body().lower()):
            raise Fail(f'the page does not show "{st.args["t"]}"; it shows: "{self._body()[:160]}"')
        return "found"

    def do_text_absent(self, st):
        self.page.wait_for_timeout(300)
        if _squash(st.args["t"]).lower() in self._body().lower():
            raise Fail(f'the page shows "{st.args["t"]}" but should not')
        return "not shown"

    def do_no_error(self, st):
        self.page.wait_for_timeout(300)
        errs = self._error_texts()
        if errs:
            raise Fail("an error message is shown: " + "; ".join(errs[:3]))
        return "none shown"

    def do_error(self, st):
        want = (st.args.get("t") or "").lower()
        ok = lambda: any(want in e.lower() for e in self._error_texts()) if want else bool(self._error_texts())
        if not self._wait_for(ok, 2000):
            raise Fail("no error message is shown" + (f' containing "{st.args["t"]}"' if want else "")
                       + (": " + "; ".join(self._error_texts()[:3]) if self._error_texts() else ""))
        return "; ".join(self._error_texts()[:2])

    def do_field_valid(self, st):
        f, shown, how = self._find_field(st.args["target"])
        el = self._form().locator(f["selector"]).first
        invalid = (not el.evaluate("e => e.validity ? e.validity.valid : true")
                   or el.get_attribute("aria-invalid") == "true" or f["name"] in self.refused)
        want_invalid = st.args["state"].lower() in ("invalid", "rejected")
        if invalid != want_invalid:
            raise Fail(f'"{shown}" is {"invalid" if invalid else "valid"}, expected {"invalid" if want_invalid else "valid"}')
        return f'"{shown}" is {"invalid" if invalid else "valid"}'

    def do_field_value(self, st):
        f, shown, how = self._find_field(st.args["target"])
        got = self._form().locator(f["selector"]).first.input_value()
        if got != st.args["t"]:
            raise Fail(f'"{shown}" holds "{got}", expected "{st.args["t"]}"')
        return "matches"

    def _verdict(self):
        if self.verdict:
            return self.verdict
        return "reject" if self.refused and not self.exchange else None

    def do_verdict(self, st):
        want = "accept" if st.args["v"].lower() in ("accepted", "successful", "ok") else "reject"
        got = self._verdict()
        if got is None:
            raise Inconclusive("no request was sent and no error was shown, so the outcome cannot be judged")
        if got == want:
            return f"{got}ed" if got == "reject" else "accepted"
        status = self.exchange.get("status")
        raise Fail(("the server crashed (HTTP %s) instead of rejecting cleanly" % status) if got == "error"
                   else f'the form was {"accepted" if got == "accept" else "rejected"}'
                   + (f" (HTTP {status})" if status else ""))

    def do_status(self, st):
        got = self.exchange.get("status")
        if got is None:
            raise Inconclusive("no response was observed")
        if str(got) != st.args["code"]:
            raise Fail(f"the response status was {got}, expected {st.args['code']}")
        return f"HTTP {got}"

    def _compare(self, label, got, st):
        how, want = st.args["how"].lower(), st.args["t"]
        ok = (got == want if how == "is" else want in got if how == "contains" else got.endswith(want))
        if not ok:
            raise Fail(f'the {label} is "{got}", expected it to {how} "{want}"')
        return got

    def do_url(self, st):
        return self._compare("url", self.page.url, st)

    def do_title(self, st):
        return self._compare("title", self.page.title(), st)

    def do_ai_assert(self, st):
        if not self.use_ai:
            raise Inconclusive("a plain-English check needs AI: run with --ai (or use a recognised expectation)")
        verdict, reason = ai.judge(st.args["statement"], self._body(), self.page.url)
        if verdict is None:
            raise Inconclusive("the AI could not tell: " + reason)
        if not verdict:
            raise Fail("the AI judged this false: " + reason)
        return "AI: " + reason

    def do_free(self, st):
        if not self.use_ai:
            raise Authoring('step not understood; reword it (see the step list in scenario.py) or run with --ai')
        fields = [locate.display(dict(texts=[("label", f.get("label")), ("placeholder", f.get("placeholder")),
                                              ("name", f["name"])])) for f in self._fields()]
        buttons = [d["text"] for d in self._form().locator(BTN).evaluate_all(BTN_JS) if d["text"]]
        lines = ai.interpret(st.args["sentence"], fields, buttons)
        if not lines:
            raise Authoring("the AI could not express this step in the supported forms")
        parsed = []
        for line in lines:  # validate every step before running any, so a half-understood sentence does nothing
            new = parse_step(line, st.line)
            if not new or new.kind in ("free", "ai_assert"):
                raise Authoring(f'the AI proposed a step that is not supported: "{line}"')
            parsed.append((line, new))
        done = [f"{line}  ->  {getattr(self, 'do_' + new.kind)(new) or 'ok'}" for line, new in parsed]
        return "AI read it as: " + "  |  ".join(done)

    # ---- one scenario -----------------------------------------------------------------------------
    def run(self, sc):
        trace, status, why = [], "passed", ""
        rank = {"passed": 0, "inconclusive": 1, "error": 2, "failed": 3}
        halted = False
        for n, st in enumerate(sc.steps, 1):
            if halted:
                trace.append(f"skip  {n}. {st.text}")
                continue
            try:
                detail = getattr(self, "do_" + st.kind)(st)
                trace.append(f"ok    {n}. {st.text}" + (f"   -> {detail}" if detail else ""))
            except (Fail, Authoring, Inconclusive) as e:
                new = {Fail: "failed", Authoring: "error", Inconclusive: "inconclusive"}[type(e)]
                mark = {"failed": "FAIL ", "error": "ERROR", "inconclusive": "?    "}[new]
                trace.append(f"{mark} {n}. {st.text}   -> {e}")
                if rank[new] > rank[status]:
                    status, why = new, f"step {n}: {e}"
                halted = new != "inconclusive"
        return status, (why or f"all {len(sc.steps)} steps passed"), trace


def run_scenarios(s):
    """Run every scenario in s.scenarios and record one result per scenario.
    s.grep keeps only matching names/tags; s.retries re-runs a failed scenario (a pass on a retry is reported
    as flaky, never hidden); s.use_cache lets AI decisions for the same sentence and page be reused."""
    scenarios, problems = load_all(s.scenarios)
    total = len(scenarios)
    scenarios = select(scenarios, getattr(s, "grep", None))
    if getattr(s, "grep", None):
        s.progress(f'--grep "{s.grep}" kept {len(scenarios)} of {total} scenario(s)')
    ai.use_cache = getattr(s, "use_cache", True)
    ai.stats.update(calls=0, cached=0)
    if getattr(s, "use_ai", False):
        name = ai.provider()
        s.progress(f"AI help is on (provider: {name})" if name != "none" else
                   "AI help was requested but no provider is available (set OPENROUTER_API_KEY in .env, start Ollama or set OPENAI_API_KEY)")
        if name == "none":
            s.warnings.append("--ai was requested but no AI provider is available; free-form steps and "
                              "plain-English expectations were not evaluated")
    for where, msg in problems:
        s.add("scenario", "Scenario file problem", "error", technique="Scenario", expected="valid scenario file",
              actual=msg, requirement=where)
    if not scenarios and not problems:
        s.warnings.append("No scenarios were found in " + str(s.scenarios) if not total else
                          f'No scenario matches --grep "{s.grep}"')
    runner = Runner(s)
    retries = getattr(s, "retries", 0)
    for sc in scenarios:
        t = time.time()
        if not sc.steps:
            s.add("scenario", sc.name, "error", technique="Scenario", expected="at least one step",
                  actual="the scenario has no steps", started=t, requirement=f"{sc.source}:{sc.line}")
            continue
        attempt = 0
        while True:
            try:
                runner.start()
                status, actual, trace = runner.run(sc)
            except Exception as e:
                status, actual, trace = "failed" if isinstance(e, Fail) else "error", str(e).splitlines()[0][:300], []
            if status != "failed" or attempt >= retries:
                break
            attempt += 1
            s.progress(f'RETRY {attempt}/{retries}  scenario: {sc.name}')
        shot = s.shot() if status in ("failed", "error") else None
        outputs = {"trace": "\n".join(trace) or "(did not start)"}
        if attempt:
            outputs["retries"] = f"{attempt} retr{'y' if attempt == 1 else 'ies'} used"
            if status == "passed":
                actual += f" (FLAKY: passed only on retry {attempt})"
                s.warnings.append(f'Scenario "{sc.name}" is flaky: it failed, then passed on retry {attempt}.')
        if sc.tags:
            outputs["tags"] = ", ".join(sorted(sc.tags))
        if runner.exchange:
            outputs["last response"] = f'{runner.exchange["method"]} {runner.exchange["url"]} -> HTTP ' \
                                       f'{runner.exchange["status"]} {runner.exchange["body"][:300]}'
        if runner.healed:
            outputs["healed locators"] = "; ".join(runner.healed)
            s.warnings.append(f'Scenario "{sc.name}" found {len(runner.healed)} element(s) by a flexible match '
                              f'(self-healed): {runner.healed[0]}' + (" ..." if len(runner.healed) > 1 else "")
                              + ". Reword the step to match the label exactly to make it strict.")
        s.add("scenario", sc.name, status, technique="Scenario", expected="every step succeeds", actual=actual,
              severity=sc.severity, started=t, screenshot=shot, requirement=f"{sc.source}:{sc.line}",
              inputs={"steps": "\n".join(st.text for st in sc.steps)}, outputs=outputs)
    if getattr(s, "use_ai", False) and (ai.stats["calls"] or ai.stats["cached"]):
        s.progress(f'AI: {ai.stats["calls"]} model call(s), {ai.stats["cached"]} answered from the action cache')


# ---- starter scenarios from the form on the page -------------------------------------------------------
def _label(f):
    raw = f.get("label") or f.get("aria") or f.get("placeholder") or f["name"]
    return re.sub(r"\s*(\*|\(optional\)|\(required\))\s*", " ", " ".join(str(raw).split())).strip().replace('"', "'")


def generate(s):
    """Plain-English scenarios for the discovered form: a valid submission, and each required field left blank."""
    form = s.page.locator("form").nth(s.form) if s.form >= 0 else s.page.locator("body")
    try:
        button = form.locator(SUBMIT).first.evaluate("e => (e.innerText || e.value || '').trim()") or "Submit"
    except Exception:
        button = "Submit"
    button = button.replace('"', "'")

    def fills(skip=None):
        out = []
        for f in s.fields:
            if f["name"] == skip:
                out.append(f'  uncheck "{_label(f)}"' if f["type"] == "checkbox" else f'  clear "{_label(f)}"')
            elif f["type"] in ("checkbox", "radio"):
                out.append(f'  check "{_label(f)}"')
            elif f["type"] != "file" and s.valid.get(f["name"]) is not None:
                out.append(f'  fill "{_label(f)}" with {{valid}}')
        return out
    lines = [f"# Generated by webtester from {s.url}. Edit freely: every step is plain English.",
             "# Fields and buttons are found by their visible label, so a renamed id or name will not break these.",
             "# Run:  python -m webtester URL --scenarios THIS_FILE", "",
             "Scenario: A fully valid submission is accepted", "  Severity: critical", "  open the form",
             *fills(), f'  click "{button}"', "  expect the response is accepted", "  expect no error message", ""]
    for f in s.fields:
        if s.rules[f["name"]].get("required") and f["type"] != "radio":
            lines += [f'Scenario: Submitting without "{_label(f)}" is rejected', "  open the form", *fills(f["name"]),
                      f'  click "{button}"', "  expect the response is rejected", ""]
    return "\n".join(lines)
