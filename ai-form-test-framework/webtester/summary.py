"""Plain-English summary of a finished test report.

This module only READS the report dict that webtester.engine.Session.run() already produces
(the same data that is saved as results/runs/<id>/report.json) and explains every part of it
for a non-technical reader. It never runs a test and never changes how results are produced.

    from webtester.summary import plain_summary
    text = plain_summary(report_dict)
"""
import re

LEVELS = ("unit", "functional", "api", "security", "accessibility", "elements", "performance", "scenario")

LEVEL_TEXT = {
    "unit": ("Field checks (in the browser)",
             "Each box on the form is tried on its own with good and bad values. Nothing is sent to the "
             "website's server; the tool only asks the browser whether it would accept the value."),
    "functional": ("End-to-end checks (real submissions)",
                   "The form is filled in and the Submit button is really pressed, like a visitor would do, "
                   "to see what the website does with a complete form, an empty form, and a form with one "
                   "required box left blank."),
    "api": ("Server checks (browser bypassed)",
            "The tool skips the page and sends the same data straight to the website's server. This shows "
            "whether the server protects itself, or only relies on the page to stop bad data."),
    "security": ("Security smoke checks",
                "Quick, harmless attack-style inputs (a script tag, database trick characters, a 10,000-"
                "character text) are sent to see whether the site crashes or repeats dangerous text back. "
                "This is a basic screening, not a full security audit."),
    "accessibility": ("Accessibility checks",
                      "Checks that every box has a label, so that people using screen readers (software that "
                      "reads the page aloud) know what each box is for."),
    "elements": ("Page element checks",
                  "Looks at the page around the form: script errors, files that failed to load, broken pictures "
                  "and links, buttons without a name, repeated ids, a missing title or language, and whether the "
                  "page spills sideways on a phone screen."),
    "performance": ("Speed and load checks",
                    "Measures how fast the page loads and how well the site copes when several people use "
                    "it at the same time."),
    "scenario": ("Plain-English scenarios",
                 "Step-by-step checks written in everyday words (for example: fill in a name, press Create Account, "
                 "expect an error). Each one runs in a real browser; boxes and buttons are found by their visible "
                 "names, so small page changes do not break them."),
}

STATUS_TEXT = {
    "passed": "the site behaved exactly as expected",
    "failed": "the site did NOT behave as expected - a real problem was found",
    "inconclusive": "the tool could not tell whether the site was right or wrong (this is never counted "
                    "as a pass)",
    "error": "the tool itself ran into trouble while running this check, so the check did not finish",
}

SEVERITY_TEXT = {
    "critical": "serious - the site could crash, expose users to risk, accept data it must refuse, or "
                "reject a perfectly valid form; fix first",
    "major": "important - a normal behaviour users rely on is wrong",
    "minor": "small - a weakness or polish issue that is unlikely to stop anyone from using the form",
}

TECHNIQUE_TEXT = {
    "Positive path": "Fill in everything correctly and make sure the form is accepted.",
    "Required": "Leave a mandatory box empty and make sure the form refuses it.",
    "Equivalence": "Try one typical example from a whole group of similar values (for example 'any "
                   "text without an @ sign' stands in for all badly written email addresses).",
    "Boundary": "Try values sitting exactly on, just below and just above the allowed limits, because "
                "mistakes tend to hide at the edges.",
    "Robustness": "Throw awkward or hostile input at the site to see whether it copes safely.",
    "Static check": "Inspect the page's structure without typing anything.",
    "Page timing": "Time how long the page takes to load (three fresh loads, middle value kept).",
    "Load": "Have several simulated visitors use the form at once for a few seconds.",
}

TYPE_TEXT = {
    "text": "plain text", "email": "an email address", "password": "a password", "number": "a number",
    "tel": "a phone number", "date": "a date", "url": "a web address", "checkbox": "a tick box",
    "radio": "a choice button", "select": "a drop-down list", "textarea": "a longer text area",
    "file": "a file upload", "search": "a search box",
}

BOUNDARY_TEXT = {
    "min-1": "one below the smallest allowed",
    "min": "exactly the smallest allowed",
    "max": "exactly the largest allowed",
    "max+1": "one above the largest allowed",
}

WARNING_MEANING = [
    ("not inside a <form>", "The boxes on this page are not part of a standard form (for example a "
     "step-by-step wizard built with scripts), so the tool could not submit them and skipped the "
     "submission, server and security checks."),
    ("Hidden or later-step controls", "Some boxes are hidden or appear only in a later step. The tool can "
     "only test what is visible on the first screen, so those boxes were left untested."),
    ("is not in the requirements", "The requirements document does not mention this box, so the tool fell "
     "back to the rules written in the page's own code."),
    ("No valid sample value could be built", "The tool could not invent a correct example for this box "
     "(rules may be too strict or unusual), so a fully valid test form could not be built."),
    ("valid baseline was not accepted", "The tool's own correctly filled form was refused by the site. "
     "Because of that, the tool cannot be sure why other forms were refused, so those results are marked "
     "'inconclusive' instead of 'passed'."),
    ("tests skipped: the form sent no request to replay", "Pressing Submit did not send anything the tool "
     "could copy, so the server and security checks were skipped."),
    ("load test was skipped", "No submission was observed, so the multi-visitor speed test could not be "
     "built and was skipped."),
]


def _http(code):
    names = {200: "OK", 201: "created", 204: "no content", 301: "permanent redirect",
             302: "redirect - after a successful submit sites often send you to another page",
             303: "redirect", 307: "temporary redirect", 400: "bad request - the server refused the data",
             401: "not authorised - login missing or wrong", 403: "forbidden", 404: "page not found",
             405: "method not allowed", 408: "request timed out", 422: "data refused as invalid",
             429: "too many requests", 500: "internal server error - the site crashed",
             502: "bad gateway", 503: "service unavailable", 504: "gateway timeout"}
    family = ("success" if code < 300 else "redirect" if code < 400 else
              "the server refused or complained about the request" if code < 500 else
              "a fault on the server side")
    return names.get(code, family)


def _range(rules, lo, hi, unit, label):
    a, b = rules.get(lo), rules.get(hi)
    unit = " " + unit if unit else ""
    if a is not None and b is not None:
        return f"{label} between {a} and {b}{unit}"
    if a is not None:
        return f"{label} of at least {a}{unit}"
    if b is not None:
        return f"{label} of at most {b}{unit}"
    return None


def rule_words(rules):
    out = ["must be filled in" if rules.get("required") else "may be left empty"]
    if rules.get("type"):
        out.append("expects " + TYPE_TEXT.get(rules["type"], rules["type"]))
    for parts in (("min", "max", "", "a value"), ("min_len", "max_len", "characters", "a length"),
                  ("min_digits", "max_digits", "digits", "a count")):
        text = _range(rules, parts[0], parts[1], parts[2], parts[3])
        if text:
            out.append(text)
    if rules.get("pattern"):
        out.append("must follow a required format (pattern)")
    if rules.get("no_digits"):
        out.append("must not contain numbers")
    if rules.get("no_special"):
        out.append("must not contain special characters")
    return "; ".join(out)


def actual_words(r):
    a = str(r.get("actual") or "")
    simple = {
        "browser would reject": "the browser itself would refuse this input",
        "browser would accept": "the browser would accept this input",
        "blocked by browser validation": "the browser stopped the form from being sent (its built-in "
                                         "checks, such as 'please fill out this field')",
        "blocked by page validation with an error message": "the page showed its own error message and "
                                                            "did not send the data",
        "no request was sent and no error was shown": "nothing visible happened - no data was sent and no "
                                                      "error appeared, so the tool could not tell what the "
                                                      "page did",
        "no submit control found": "no Submit button could be found on the form",
        "labelled": "the box has a label",
        "no label": "the box has no label",
    }
    if a in simple:
        return simple[a]
    m = re.match(r"HTTP (\d{3})\s*(.*)", a, re.S)
    if m:
        code, rest = int(m.group(1)), m.group(2)
        text = f"the website replied with code {code} ({_http(code)})"
        if "payload reflected unescaped" in rest:
            text += ", and it repeated the dangerous text back on the page without making it safe"
            rest = rest.replace(", payload reflected unescaped", "").strip(", ")
        if rest:
            text += f"; the start of its message was: \"{rest[:120]}\""
        return text
    if a.startswith("control refused the input"):
        return "the box would not even accept the value typed into it (" + a.split(":", 1)[-1].strip() + ")"
    if a.startswith("request failed"):
        return "the test request could not be completed (" + a.split(":", 1)[-1].strip() + ")"
    m = re.match(r"load (\d+) ms, TTFB (\d+) ms", a)
    if m:
        return (f"the page took {m.group(1)} ms to finish loading, and the site's first reply arrived "
                f"after {m.group(2)} ms")
    m = re.match(r"p95 (\d+) ms", a)
    if m:
        return f"95 out of 100 requests were answered within {m.group(1)} ms"
    m = re.match(r"([\d.]+)% of (\d+) requests", a)
    if m:
        return f"{m.group(1)}% of {m.group(2)} requests failed"
    return a or "-"


def expected_words(r):
    e = str(r.get("expected") or "")
    if e == "accept":
        return "the form should ACCEPT it"
    if e == "reject":
        return "the form should REFUSE it"
    if e == "safe handling":
        return "the site should cope safely - no crash and nothing dangerous echoed back"
    if e == "label or aria-label":
        return "the box should carry a label (visible, or hidden for screen readers)"
    m = re.match(r"<=\s*([\d.]+)\s*(ms|%)", e)
    if m:
        return f"no more than {m.group(1)} {'milliseconds' if m.group(2) == 'ms' else 'percent'}"
    return e or "-"


def attempt_words(r):
    t = str(r.get("title") or "")
    f = r.get("field") or ""
    box = f"the '{f}' box" if f else "the form"
    fixed = {
        "blank value": f"left {box} empty",
        "optional field left blank": f"left the optional {box} empty",
        "non-numeric text": f"typed letters into {box}, which is meant for numbers",
        "address without @": f"typed an email address with no @ sign into {box}",
        "address without domain": f"typed an email address with nothing after the @ into {box}",
        "letters instead of digits": f"typed letters into {box}, which expects digits",
        "value violating the pattern": f"typed symbols that break the required format into {box}",
        "digits in a letters-only field": f"typed a number into {box}, which should hold letters only",
        "special characters": f"typed special characters (like @ and #) into {box}",
        "Fully valid submission is accepted": "filled in every box correctly and pressed Submit",
        "Empty form is not submitted": "pressed Submit with every box empty",
        "Submission without this required field is stopped": f"filled in everything except {box} and "
                                                              "pressed Submit",
        "script injection is not reflected": f"sent a script tag (<script>...) as the value of {box}",
        "SQL metacharacters cause no server error": f"sent database trick characters (' OR '1'='1' --) "
                                                    f"as the value of {box}",
        "10,000 character input causes no server error": f"sent a 10,000-character text as the value of {box}",
        "Control has an accessible name (WCAG 4.1.2)": f"checked whether {box} has a label",
        "Level aborted": "ran this group of checks",
    }
    if t in fixed:
        return fixed[t]
    m = re.match(r"^(min-1|min|max|max\+1) \((-?\d+)\)$", t)
    if m:
        return f"entered {m.group(2)} into {box} - {BOUNDARY_TEXT[m.group(1)]} value"
    m = re.match(r"^(\d+) (characters|digits) \((min-1|min|max|max\+1)\)$", t)
    if m:
        return f"entered {m.group(1)} {m.group(2)} into {box} - {BOUNDARY_TEXT[m.group(3)]} length"
    if t.startswith("Median page load"):
        return "loaded the page three times from scratch and took the middle time"
    if t.startswith("95th percentile"):
        return "had several simulated visitors submit the form repeatedly and measured the slowest 5%"
    if t.startswith("Error rate under load"):
        return "counted how many requests failed while several simulated visitors used the form"
    return t


def meaning_words(r):
    st, lv, e = r.get("status"), r.get("level"), r.get("expected")
    a = str(r.get("actual") or "")
    if st == "error":
        return ("The tool hit a technical problem while running this group of checks, so they did not "
                "complete. This does not necessarily mean your website is faulty.")
    if st == "inconclusive":
        return ("The tool could not decide whether the site was right or wrong - for example the site "
                "gave no clear success or error signal, or the tool's own correct form was not accepted "
                "first. Check this one by hand.")
    if "reflected unescaped" in a:
        return ("The site echoed the attack text back unprotected. Attackers could abuse this to run "
                "harmful scripts in other visitors' browsers.")
    if re.match(r"HTTP 5", a):
        return ("The server crashed on this input instead of politely refusing it. Crashes can lose "
                "data and can be a way into the system.")
    if lv == "accessibility":
        return "People using screen readers will not know what this box is for."
    if lv == "performance":
        return "The site was slower, or failed more often, than the limit that was set for this run."
    if e == "reject":
        if lv == "unit":
            return ("The browser would let this wrong value through; the box itself does not block it. "
                    "The server may still catch it - see the server checks.")
        return "Wrong or missing information was let through, so bad data could reach the website's records."
    if e == "accept":
        return "A correct entry was wrongly refused, so genuine visitors could be turned away."
    return "The result was different from what was expected."


def _pct(n, d):
    return f"{(100.0 * n / d):.0f}%" if d else "n/a"


def _insight_lines(rep):
    ins = rep.get("insights") or {}
    obs = ins.get("observations") or []
    if not obs and not ins.get("summary"):
        return []
    out = ["", "OBSERVATIONS AND BUG DETECTION", "-" * 29]
    if ins.get("summary"):
        out += [f"AI summary ({(ins.get('ai') or {}).get('model')}): {ins['summary']}", ""]
    for o in obs:
        out.append(f"[{o['severity'].upper()}] ({'AI' if o['source'] == 'ai' else 'rules'}) {o['title']}: {o['detail']}"
                   + (f" Tests: {', '.join(o['tests'])}." if o.get("tests") else ""))
    for tid, n in (ins.get("bug_notes") or {}).items():
        out.append(f"{tid}: likely cause - {n.get('cause', '')} Suggested fix - {n.get('fix', '')} (AI)")
    return out


def plain_summary(rep):
    """Return a plain-English explanation of every part of the report."""
    s = rep.get("summary", {})
    results = rep.get("results", [])
    fields = rep.get("fields", [])
    perf = rep.get("performance", {}) or {}
    warnings = rep.get("warnings", []) or []
    total = s.get("total", len(results))
    passed, failed = s.get("passed", 0), s.get("failed", 0)
    inc, err = s.get("inconclusive", 0), s.get("error", 0)
    L = []

    def head(title):
        L.extend(["", title.upper(), "-" * len(title)])

    L.extend(["PLAIN-ENGLISH TEST SUMMARY", "=" * 26, ""])
    crit = [r for r in results if r.get("status") == "failed" and r.get("severity") == "critical"]
    if not total:
        verdict = "No checks were run, so there is nothing to report."
    elif not failed and not err and not inc:
        verdict = f"Good news: all {total} checks passed and no problems were found."
    elif not failed and not err:
        verdict = (f"No confirmed problems, but {inc} of {total} checks could not be judged "
                   f"(marked 'inconclusive') and need a manual look.")
    else:
        verdict = (f"{failed} problem(s) were found out of {total} checks ({passed} passed)"
                   + (f", {len(crit)} of them serious" if crit else "")
                   + (f". In addition {err} check(s) could not finish" if err else "")
                   + (f" and {inc} could not be judged" if inc else "") + ".")
    L.append("OVERALL RESULT: " + verdict)
    L.extend(_insight_lines(rep))

    head("1. About this test run")
    L.append(f"Website tested (url): {rep.get('url', '-')}")
    L.append("   The web address of the form the tool opened and tested.")
    if rep.get("srs"):
        L.append(f"How it was judged (mode): {rep.get('mode')} - using the requirements file '{rep['srs']}'.")
        L.append("   'Correct behaviour' was taken from the written requirements (SRS = Software "
                 "Requirements Specification).")
    else:
        L.append(f"How it was judged (mode): {rep.get('mode', '-')} - no requirements file was supplied.")
        L.append("   The tool worked like an outsider: it read the rules the page itself declares (for "
                 "example 'required', 'maximum length') and checked the site obeys them.")
    L.append(f"Started (started): {rep.get('started', '-')}")
    L.append("   The local date and time the run began.")
    L.append(f"Time taken (duration_s): {rep.get('duration_s', '-')} seconds")
    L.append("   How long the whole run lasted.")
    L.append(f"Run ID (id): {rep.get('id', '-')}")
    L.append("   A unique label made of the date, the time and four random characters. The full "
             "details are saved in the folder results/runs/<this ID>/.")

    head("2. The scoreboard")
    L.append(f"Total checks (total): {total}")
    L.append("   Every individual check carried out, added together.")
    L.append(f"Passed (passed): {passed} ({_pct(passed, total)})")
    L.append("   The site behaved exactly as expected.")
    L.append(f"Failed (failed): {failed}")
    L.append("   The site did NOT behave as expected - a real problem.")
    L.append(f"Inconclusive (inconclusive): {inc}")
    L.append("   The tool could not tell right from wrong. These are never counted as passes.")
    L.append(f"Error (error): {err}")
    L.append("   The tool itself had trouble running the check; it says nothing about the site.")

    head("3. The boxes (fields) found on the form")
    if not fields:
        L.append("No form boxes were recorded.")
    for f in fields:
        mine = [r for r in results if r.get("field") == f["name"]]
        bad = sum(r["status"] == "failed" for r in mine)
        src = ("the written requirements (SRS)" if f.get("source") == "SRS"
               else "rules declared in the page's own code (HTML)")
        L.append(f"* '{f['name']}' - {TYPE_TEXT.get(f.get('type'), f.get('type'))}")
        L.append(f"    Rules applied (rules): {rule_words(f.get('rules', {}))}")
        L.append(f"    Where those rules came from (source): {src}")
        L.append(f"    Checks aimed at this box: {len(mine)}; problems found: {bad}")
    L.append("")
    L.append("Name (name) is the box's technical name; type (type) is the kind of information it collects.")

    head("4. Results by kind of check (level)")
    for lv in LEVELS:
        mine = [r for r in results if r.get("level") == lv]
        if not mine:
            continue
        title, text = LEVEL_TEXT[lv]
        counts = {k: sum(r["status"] == k for r in mine) for k in STATUS_TEXT}
        L.append(f"* {title} [level = {lv}]: {len(mine)} checks - {counts['passed']} passed, "
                 f"{counts['failed']} failed, {counts['inconclusive']} inconclusive, {counts['error']} error")
        L.append("    " + text)
    skipped = [lv for lv in LEVELS if lv != "scenario" and not any(r.get("level") == lv for r in results)]
    if skipped:
        L.append("Not run or produced no checks: " + ", ".join(skipped)
                 + " (switched off for this run, or skipped - see the notes in section 7).")

    head("5. Problems and open questions in detail")
    flagged = [r for r in results if r.get("status") != "passed"]
    if not flagged:
        L.append("None. Every check passed.")
    order = {"failed": 0, "error": 1, "inconclusive": 2}
    for r in sorted(flagged, key=lambda x: order.get(x["status"], 3)):
        label = {"failed": "PROBLEM", "error": "TOOL ERROR", "inconclusive": "UNSURE"}.get(r["status"], r["status"])
        L.append(f"[{label}] {r['id']} - {r.get('title')}" + (f"  (box: {r['field']})" if r.get("field") else ""))
        L.append(f"    What the tool did: {attempt_words(r)}.")
        L.append(f"    What should have happened: {expected_words(r)}.")
        L.append(f"    What actually happened: {actual_words(r)}.")
        L.append(f"    Why it matters: {meaning_words(r)}")
        if r.get("severity"):
            L.append(f"    Seriousness (severity = {r['severity']}): {SEVERITY_TEXT.get(r['severity'], '')}")
        if r.get("requirement"):
            L.append(f"    Rule came from (requirement): {r['requirement']}")
        if r.get("ms"):
            L.append(f"    Check took (ms): {r['ms']} milliseconds (1000 ms = 1 second)")
        if r.get("screenshot"):
            L.append(f"    Screenshot (screenshot): {r['screenshot']} - a picture of the page at the moment "
                     f"of the problem, saved in the run's folder.")
        L.append("")

    head("6. Speed and load measurements (performance)")
    page, load = perf.get("page"), perf.get("load")
    if not page and not load:
        L.append("No speed measurements were taken in this run.")
    if page:
        L.append(f"Page load time (page.load): {page.get('load')} ms")
        L.append("   Time until the page had fully finished loading (middle of 3 fresh loads). 1000 ms = 1 second.")
        L.append(f"First reply time (page.ttfb): {page.get('ttfb')} ms")
        L.append("   'Time To First Byte' - how long the website took to start answering.")
    if load:
        L.append(f"Simulated visitors (load.users): {load.get('users')}")
        L.append("   How many pretend visitors used the form at the same time.")
        L.append(f"Requests sent (load.requests): {load.get('requests')}")
        L.append("   Total submissions made by all pretend visitors during the test.")
        L.append(f"Requests per second (load.rps): {load.get('rps')}")
        L.append("   How many submissions the site handled each second (its throughput).")
        L.append(f"Typical response time (load.p50): {load.get('p50')} ms")
        L.append("   The median: half of all responses were faster than this, half slower.")
        L.append(f"Slow-case response time (load.p95): {load.get('p95')} ms")
        L.append("   95 out of every 100 responses were faster than this. It shows what unlucky visitors "
                 "experience, so it is the main speed measure.")
        L.append(f"Very slow-case response time (load.p99): {load.get('p99')} ms")
        L.append("   99 out of every 100 responses were faster than this - the near-worst case.")
        L.append(f"Failure rate (load.error_pct): {load.get('error_pct')}%")
        L.append("   Share of submissions that were refused or failed. The run allows at most 1%.")

    head("7. Notes from the tool (warnings)")
    if not warnings:
        L.append("No warnings - the tool could examine everything it set out to.")
    for w in warnings:
        L.append(f"* {w}")
        meaning = next((m for key, m in WARNING_MEANING if key in w), None)
        if meaning:
            L.append("    Meaning: " + meaning)

    head("8. Every check, one line each")
    mark = {"passed": "PASS", "failed": "FAIL", "inconclusive": "UNSURE", "error": "ERROR"}
    for r in results:
        L.append(f"{mark.get(r['status'], r['status']):6} {r['id']} [{r.get('level')}] "
                 f"{('box ' + r['field'] + ': ') if r.get('field') else ''}{attempt_words(r)} -> "
                 f"expected: {expected_words(r)}; result: {actual_words(r)}.")

    head("9. Glossary - what each column of the detailed results means")
    L.extend([
        "id          Check number (TC001, TC002 ...) in the order the checks were carried out.",
        "level       The kind of check: unit, functional, api, security, accessibility or performance (section 4).",
        "field       The form box the check was aimed at; blank when it concerns the whole form or page.",
        "title       A short name saying what was tried.",
        "technique   The testing method used:",
    ])
    for k, v in TECHNIQUE_TEXT.items():
        L.append(f"              - {k}: {v}")
    L.extend([
        "expected    What the site should do: accept the input, refuse it, cope safely, or stay within a limit.",
        "actual      What the site really did, written in plain words in this summary.",
        "status      The verdict:",
    ])
    for k, v in STATUS_TEXT.items():
        L.append(f"              - {k}: {v}")
    L.append("severity    How serious a failed check is (left blank when it passed):")
    for k, v in SEVERITY_TEXT.items():
        L.append(f"              - {k}: {v}")
    L.extend([
        "ms          How long that single check took, in milliseconds (1000 ms = 1 second).",
        "screenshot  File name of a picture of the page, taken for some failures; empty if none was taken.",
        "requirement Where the rule behind the check came from: SRS (written requirements) or HTML "
        "(the page's own code).",
        "",
        "HTTP codes seen in results: 2xx = success; 3xx = redirect to another page (often normal after a "
        "successful submit); 4xx = the server refused the request (normal when bad data is sent); "
        "5xx = the server crashed (always a problem).",
    ])
    return "\n".join(L) + "\n"
