"""Bug detection and observations for a finished run.

analyze(rep, prev, use_ai) -> dict stored in report["insights"] and drawn on the bug dashboard:
  observations  patterns a tester would point out, found by RULES (always, offline): server errors, server not
                enforcing what the browser enforces, hotspot fields, leaked errors, regressions since the previous
                run, coverage gaps. With AI on, the model adds observations of its own (marked "ai").
  bug_notes     per failed test id: likely cause and suggested fix written by the AI (marked "ai").
  summary       short AI summary of the run (empty without AI).
The AI only annotates: it never changes a test status, and notes for unknown test ids are dropped.
Prompts contain test titles, field names, expected/actual text and rule summaries; typed values are not sent."""
import time

from . import ai, history

SEV = ("critical", "major", "minor", "info")
SYSTEM = ("You are a senior QA engineer reviewing the results of an automated web-form test run. "
          "Answer ONLY with one JSON object, no prose.")
MAX_BUGS_IN_PROMPT = 25


def _ids(rows, n=12):
    return [r["id"] for r in rows][:n]


def _http_status(r):
    out = r.get("outputs")
    st = out.get("status") if isinstance(out, dict) else None
    return st if isinstance(st, int) else None


def rule_observations(rep, prev=None):
    results = rep.get("results", [])
    bad = [r for r in results if r["status"] in ("failed", "error")]
    obs = []

    def add(severity, title, detail, rows=()):
        obs.append(dict(source="rules", severity=severity, title=title, detail=detail, tests=_ids(rows)))

    five = [r for r in results if (_http_status(r) or 0) >= 500]
    if five:
        fields = sorted({r["field"] or "page" for r in five})
        add("critical", "The server crashed on some input",
            f"{len(five)} request(s) returned HTTP 5xx (fields: {', '.join(fields)}). An unhandled exception in the "
            "backend usually means missing validation or error handling.", five)
    leaks = [r for r in bad if any(w in str(r.get("actual")) for w in ("leaked", "reflected"))]
    if leaks:
        add("critical", "Internal details leaked or input reflected unescaped",
            "Responses exposed stack traces/database errors or echoed markup back without escaping, which helps "
            "attackers and can allow script injection.", leaks)

    by_field = {}
    for r in results:
        by_field.setdefault(r["field"] or "(page)", []).append(r)
    for name, rows in sorted(by_field.items()):
        failed = lambda lv: [r for r in rows if r["level"] == lv and r["status"] == "failed"]
        ran = lambda lv: any(r["level"] == lv for r in rows)
        gap = [r for r in failed("api") if r.get("expected") == "reject"]
        if gap and ran("unit") and not failed("unit"):
            add("major", f'Server does not enforce the rules for "{name}"',
                "The browser blocks these values, but the server accepted them when the browser was bypassed. "
                "Anyone calling the API directly can store invalid data.", gap)
        elif failed("unit") and ran("api") and not failed("api"):
            add("minor", f'Browser and server disagree about "{name}"',
                "The server enforces the rule but the page's own validation does not, so users only find out "
                "after submitting.", failed("unit"))
        hot = [r for r in rows if r["status"] in ("failed", "error")]
        if name != "(page)" and len(hot) >= 3:
            add("major", f'Hotspot: "{name}" has {len(hot)} problems',
                "Several independent checks fail on the same field; fixing its validation first removes most of them.", hot)

    for level, sev, title, why in (
            ("accessibility", "minor", "Accessibility problems", "Controls without an accessible name are unusable with screen readers."),
            ("elements", "minor", "Page-quality problems", "Console errors, broken images/links or unnamed buttons were found."),
            ("performance", "major", "Performance limits exceeded", "Page load or load-test results are outside the configured limits."),
            ("ai_cases", "major", "AI-proposed edge cases revealed problems", "Unusual inputs the AI suggested were handled wrongly.")):
        rows = [r for r in bad if r["level"] == level]
        if rows:
            add(sev, f"{title} ({len(rows)})", why, rows)

    if prev is not None:
        d = history.diff(prev, rep)
        if d["new"]:
            add("major", f'{len(d["new"])} new problem(s) since run {prev["id"]}',
                "Regression: these did not fail in the previous run of this URL.", d["new"])
        if d["fixed"]:
            add("info", f'{len(d["fixed"])} problem(s) fixed since run {prev["id"]}', "Resolved since the previous run.", d["fixed"])
    inc = [r for r in results if r["status"] == "inconclusive"]
    if any(str(w).startswith("The valid baseline") for w in rep.get("warnings", [])):
        add("major", "The valid baseline submission was not accepted",
            "Rejection tests cannot be attributed to the field under test, so they are inconclusive. Check the form "
            "works with valid data first.", inc)
    elif inc:
        add("info", f"{len(inc)} check(s) could not be judged", "Inconclusive checks are never counted as passes; review them manually.", inc)
    if not bad and results:
        add("info", "No problems found", f"All {rep['summary']['passed']} judged checks passed.")
    obs.sort(key=lambda o: SEV.index(o["severity"]))
    return obs


def _prompt(rep, bad):
    lines = [f'{r["id"]} | {r["level"]} | {r["field"] or "page"} | {r["title"][:90]} | expected={str(r["expected"])[:60]} | '
             f'actual={str(r["actual"])[:140]}' for r in bad[:MAX_BUGS_IN_PROMPT]]
    fields = [f'{f["name"]} ({f["type"]}; ' + ", ".join(f"{k}={v}" for k, v in f["rules"].items()
              if k not in ("type",) and v not in (None, "", False)) + ")" for f in rep.get("fields", [])]
    s = rep["summary"]
    return (f'Web form test run on {rep["url"]} ({rep["mode"]}): {s["total"]} checks, {s["passed"]} passed, '
            f'{s["failed"]} failed, {s["error"]} errors, {s["inconclusive"]} inconclusive.\n'
            f'Fields and rules: {"; ".join(fields) or "unknown"}\n'
            "Failed or errored checks (id | level | field | title | expected | actual):\n" + "\n".join(lines) + "\n\n"
            "Reply with JSON exactly like:\n"
            '{"summary":"<2-3 sentences for a developer>",'
            '"observations":[{"title":"<short>","detail":"<1-2 sentences>","severity":"critical|major|minor|info","tests":["TC001"]}],'
            '"bugs":[{"id":"TC001","cause":"<one sentence>","fix":"<one sentence>"}]}\n'
            "Give at most 4 observations. Only use test ids from the list above.")


def _clip(v, n):
    return " ".join(str(v or "").split())[:n]


def ai_analysis(rep, bad):
    """-> (summary, observations, bug_notes, info)."""
    if ai.provider() == "none":
        return "", [], {}, dict(used=False, model=None, error="no AI provider available (set OPENROUTER_API_KEY in .env)")
    prompt, labels = _prompt(rep, bad), []

    def compute():
        obj, label = ai.ask_json(prompt, SYSTEM, 2500)
        labels.append(label)
        if not obj:
            return None
        obj["_model"] = label
        return obj

    obj = ai._cached("insights", prompt, compute)
    if not obj:
        return "", [], {}, dict(used=False, model=None, error=f"the AI gave no usable answer ({labels[0] if labels else 'no answer'})"[:200])
    known = {r["id"] for r in bad}
    observations = []
    for o in obj.get("observations") or []:
        if isinstance(o, dict) and o.get("title"):
            sev = o.get("severity") if o.get("severity") in SEV else "info"
            tests = [t for t in (o.get("tests") or []) if isinstance(t, str) and t in known][:12]
            observations.append(dict(source="ai", severity=sev, title=_clip(o["title"], 90), detail=_clip(o.get("detail"), 300), tests=tests))
    notes = {}
    for b in obj.get("bugs") or []:
        if isinstance(b, dict) and b.get("id") in known and (b.get("cause") or b.get("fix")):
            notes[b["id"]] = dict(cause=_clip(b.get("cause"), 300), fix=_clip(b.get("fix"), 300))
    return _clip(obj.get("summary"), 600), observations[:4], notes, dict(used=True, model=obj.get("_model") or "cache", error=None)


def analyze(rep, prev=None, use_ai=False):
    bad = [r for r in rep.get("results", []) if r["status"] in ("failed", "error")]
    inc = rep.get("summary", {}).get("inconclusive", 0)
    obs = rule_observations(rep, prev)
    out = dict(generated=time.strftime("%Y-%m-%d %H:%M:%S"), summary="", observations=obs, bug_notes={},
               ai=dict(used=False, model=None, error=None if use_ai else "AI analysis is off (run with --ai or tick the box)"))
    if use_ai and (bad or inc):
        summary, extra, notes, info = ai_analysis(rep, bad)
        out.update(summary=summary, bug_notes=notes, ai=info)
        out["observations"] = sorted(obs + extra, key=lambda o: SEV.index(o["severity"]))
    elif use_ai:
        out["ai"]["error"] = "nothing failed, so no AI analysis was needed"
    return out


def refresh(run_id, runs_dir, use_ai=True):
    """Recompute and save the insights of a saved run, then rebuild its dashboard. Returns the dashboard path."""
    import json
    from pathlib import Path
    from . import dashboard
    run_dir = Path(runs_dir) / run_id
    rep = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    rep["insights"] = analyze(rep, history.previous(runs_dir, rep), use_ai)
    (run_dir / "report.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    out = run_dir / "dashboard.html"
    out.write_text(dashboard.build(rep, run_dir, runs_dir), encoding="utf-8")
    return out
