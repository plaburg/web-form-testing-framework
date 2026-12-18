"""
User stories, bug detection and observations for the latest test run.

    py ai_wrapper/insights.py [--no-llm]

Inputs  : results/test_errors.json (failures), results/quality.db (per-field pass/fail), the feature model,
          results/locust_stats.csv, results/ai_cases_case*.json, srs/*.md
Outputs : results/insights.json  (read by dashboard/build_dashboard.py)
          results/user_stories.md (paste into a backlog)

Trust model (same as report_summary.py): bug detection, severity and all numbers are computed here from test
evidence. The LLM (OpenRouter FREE models via llm_client) only drafts user stories and adds wording/suggested
fixes/extra observations. If no model is reachable, deterministic output is produced and "source" says which
one wrote each item, so the dashboard is always populated and always honest about origin.
"""
import csv
import glob
import json
import os
import re
import sqlite3
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ai_wrapper.llm_client import ask_json, active_provider, info as llm_info  # noqa: E402

RESULTS_DIR = os.path.join(ROOT, "results")
SRS_DIR = os.path.join(ROOT, "srs")
OUT_JSON = os.path.join(RESULTS_DIR, "insights.json")
OUT_MD = os.path.join(RESULTS_DIR, "user_stories.md")
SEVERITIES = ("critical", "high", "medium", "low")


# ----------------------------------------------------------------------------- loading
def _json(name):
    path = os.path.join(RESULTS_DIR, name)
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _feature_model():
    paths = [os.path.join(RESULTS_DIR, f"feature_model_case{c}.json") for c in "AB"]
    paths = [p for p in paths if os.path.exists(p)]
    if not paths:
        return {"fields": []}
    newest = max(paths, key=os.path.getmtime)
    with open(newest, encoding="utf-8") as f:
        return json.load(f)


def _srs_text(limit=3500):
    for p in sorted(glob.glob(os.path.join(SRS_DIR, "*.md"))):
        with open(p, encoding="utf-8") as f:
            return f.read()[:limit]
    return ""


def _field_outcomes():
    """{field: {"passed": n, "failed": n}} from the most recent pytest run in quality.db."""
    db = os.path.join(RESULTS_DIR, "quality.db")
    out = {}
    if not os.path.exists(db):
        return out
    try:
        with sqlite3.connect(db) as conn:
            row = conn.execute("SELECT MAX(id) FROM runs").fetchone()
            if not row or row[0] is None:
                return out
            for fields, outcome in conn.execute(
                    "SELECT target_fields, outcome FROM test_results WHERE run_id=?", (row[0],)):
                for fld in re.split(r"[,\s]+", fields or ""):
                    if not fld:
                        continue
                    slot = out.setdefault(fld, {"passed": 0, "failed": 0})
                    if outcome == "passed":
                        slot["passed"] += 1
                    elif outcome in ("failed", "error"):
                        slot["failed"] += 1
    except sqlite3.Error:
        pass
    return out


def _locust():
    path = os.path.join(RESULTS_DIR, "locust_stats.csv")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        if r.get("Name") == "Aggregated":
            return r
    return rows[-1] if rows else None


def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


# ----------------------------------------------------------------------------- user stories
def _constraint_phrases(f):
    out = []
    if f.get("required"):
        out.append(f"The {f['name']} field is mandatory; a blank value is rejected with a clear validation error.")
    else:
        out.append(f"The {f['name']} field is optional; leaving it blank does not block submission.")
    if f.get("min_len") is not None or f.get("max_len") is not None:
        out.append(f"Length must be between {f.get('min_len', 0)} and {f.get('max_len', 'unbounded')} characters.")
    if f.get("min") is not None or f.get("max") is not None:
        out.append(f"Value must be between {f.get('min', 'no minimum')} and {f.get('max', 'no maximum')} inclusive.")
    if f.get("pattern"):
        out.append(f"Value must match the documented format ({f['pattern']}).")
    out.append("Hostile input (SQL fragments, HTML/script tags) is rejected or neutralised and never crashes the server.")
    return out


def _rule_based_stories(model):
    stories = []
    for f in model.get("fields", []):
        name = f["name"]
        stories.append({
            "title": f"Enter a valid {name}",
            "as_a": "visitor completing the form",
            "i_want": f"the {name} field to accept valid values and reject invalid ones with a helpful message",
            "so_that": "I can correct mistakes immediately and my data is stored correctly",
            "acceptance_criteria": _constraint_phrases(f),
            "field": name, "priority": "high" if f.get("required") else "medium",
        })
    names = ", ".join(f["name"] for f in model.get("fields", [])) or "all fields"
    stories.append({
        "title": "Submit the completed form",
        "as_a": "visitor with valid details",
        "i_want": "to submit the form and receive a confirmation",
        "so_that": "I know my submission was accepted",
        "acceptance_criteria": [f"A submission with valid values for {names} returns success.",
                                "Invalid submissions return a 4xx validation response, never a 5xx server error."],
        "field": "", "priority": "high",
    })
    return stories


def _story_prompt(model, srs):
    brief = [{k: f.get(k) for k in ("name", "label", "type", "required", "min", "max", "min_len", "max_len", "pattern")
              if f.get(k) not in (None, "")} for f in model.get("fields", [])]
    return (
        "Write agile user stories for the web form below.\n"
        f"Fields: {json.dumps(brief, ensure_ascii=False)}\n"
        + (f"Requirements document excerpt:\n{srs}\n" if srs else "No requirements document; use only the fields above.\n")
        + "\nRules: at most 10 stories; one per field plus a few cross-cutting ones (submission, security, accessibility). "
          "Do not invent limits that are not shown above. Reply with JSON only:\n"
          '{"stories":[{"title":"","as_a":"","i_want":"","so_that":"","acceptance_criteria":["..."],'
          '"field":"<field name or empty>","priority":"high|medium|low"}]}'
    )


def _clean_story(s, valid_fields):
    if not isinstance(s, dict):
        return None
    crit = [str(c)[:240] for c in (s.get("acceptance_criteria") or []) if isinstance(c, str) and c.strip()][:6]
    title, want = str(s.get("title") or "").strip()[:100], str(s.get("i_want") or "").strip()[:240]
    if not title or not want or not crit:
        return None
    field = s.get("field") if s.get("field") in valid_fields else ""
    prio = str(s.get("priority", "medium")).lower()
    return {"title": title, "as_a": str(s.get("as_a") or "user").strip()[:80], "i_want": want,
            "so_that": str(s.get("so_that") or "").strip()[:240], "acceptance_criteria": crit,
            "field": field, "priority": prio if prio in ("high", "medium", "low") else "medium"}


def build_stories(model, use_llm, outcomes, bugs):
    source, stories = "rule_based", []
    if use_llm and model.get("fields") and active_provider() != "none":
        raw, label = ask_json(_story_prompt(model, _srs_text()), max_tokens=3000)
        items = raw.get("stories") if isinstance(raw, dict) else raw
        valid = {f["name"] for f in model.get("fields", [])}
        cleaned = [c for c in (_clean_story(s, valid) for s in (items or [])) if c]
        if len(cleaned) >= 3:
            stories, source = cleaned[:10], label
        else:
            print("Insights: model gave no usable user stories; using rule-based stories.")
    if not stories:
        stories = _rule_based_stories(model)
    for i, s in enumerate(stories, 1):
        s["id"] = f"US-{i:03d}"
        s["source"] = source
        o = outcomes.get(s["field"]) if s["field"] else None
        linked = [b["id"] for b in bugs if s["field"] and s["field"] in b["fields"]]
        s["linked_bugs"] = linked
        if linked or (o and o["failed"]):
            s["status"] = "failing"
        elif o and o["passed"]:
            s["status"] = "passing"
        else:
            s["status"] = "untested"
    return stories, source


# ----------------------------------------------------------------------------- bug detection
def _classify(err):
    text = f"{err.get('error_message', '')}\n{err.get('stack_trace', '')}".lower()
    status = err.get("http_status")
    m = re.search(r"\bgot (\d{3})\b", text)
    if m:
        status = int(m.group(1))
    if status and status >= 500:
        return ("Unhandled server error", "high",
                f"Server returned HTTP {status} instead of a validation response.",
                "Validate input before processing and return a 4xx; add an exception handler so bad input never causes a 5xx.")
    if "timeout" in text or "timed out" in text or "connection" in text:
        return ("Availability / timeout", "high", "The application did not respond in time or refused the connection.",
                "Check the app is running at the configured URL and profile slow handlers.")
    if "visual" in text or "screenshot" in text or "snapshot" in text:
        return ("Visual regression", "low", "Rendered page differs from the approved baseline.",
                "Review the diff image; update the baseline if the change is intended.")
    if re.search(r"expected 4\d\d.*got 200|expected 400.*got 2\d\d|should (have been )?reject", text) or \
            ("400" in text and "200" in text and "assert" in text):
        return ("Missing / weak validation", "medium", "Invalid input was accepted by the server.",
                "Enforce the documented rule server-side, not only in the browser.")
    return ("Unexpected behaviour", "medium", "Observed behaviour differs from the expected outcome.",
            "Reproduce with the same input and compare against the requirement.")


def detect_bugs(model):
    data = _json("test_errors.json") or {}
    bugs, seen = [], {}
    for err in data.get("errors", []):
        category, severity, summary, fix = _classify(err)
        fields = [f for f in re.split(r"[,\s]+", err.get("target_fields") or "") if f]
        key = (category, ",".join(sorted(fields)))
        if key in seen:
            seen[key]["evidence"].append(err.get("test_name", ""))
            continue
        bug = {"category": category, "severity": severity, "fields": fields,
               "title": f"{category}" + (f" on '{', '.join(fields)}'" if fields else ""),
               "summary": summary, "suggested_fix": fix, "source": "rules",
               "expected": str(err.get("expected") or "")[:240],
               "detail": str(err.get("error_message") or "").splitlines()[0][:240] if err.get("error_message") else "",
               "diagnosis": str(err.get("ai_root_cause_diagnosis") or "")[:400],
               "evidence": [err.get("test_name", "")]}
        seen[key] = bug
        bugs.append(bug)
    unsafe = [f["name"] for f in model.get("fields", [])
              if any("unsafe input" in str(n).lower() for n in (f.get("notes") or []))]
    if unsafe:
        bugs.append({"category": "Unsanitised input accepted", "severity": "high", "fields": unsafe,
                     "title": "Unsanitised input accepted by the server", "source": "rules",
                     "summary": "SQL-injection style and <script> probes were accepted without sanitisation.",
                     "suggested_fix": "Use parameterised queries, validate against an allow-list and HTML-escape on output.",
                     "expected": "Hostile input is rejected or neutralised", "detail": "", "diagnosis": "",
                     "evidence": ["black-box fuzzing probes"]})
    order = {s: i for i, s in enumerate(SEVERITIES)}
    bugs.sort(key=lambda b: order[b["severity"]])
    for i, b in enumerate(bugs, 1):
        b["id"] = f"BUG-{i:03d}"
    return bugs


def _llm_enrich(bugs, facts):
    """Let the model polish titles/fixes and add observations. Only text fields are accepted back."""
    if not bugs or active_provider() == "none":
        return []
    brief = [{"id": b["id"], "category": b["category"], "severity": b["severity"], "fields": b["fields"],
              "summary": b["summary"], "detail": b["detail"]} for b in bugs[:12]]
    prompt = ("You are a senior QA engineer. Detected defects and run facts follow.\n"
              f"Defects: {json.dumps(brief, ensure_ascii=False)}\nFacts: {json.dumps(facts)}\n"
              "For each defect give a short title (max 80 chars) and a one-sentence concrete suggested fix. "
              "Add up to 4 short observations about patterns or risks. Do not change severities or numbers. "
              'Reply with JSON only: {"bugs":[{"id":"BUG-001","title":"","suggested_fix":""}],"observations":["..."]}')
    raw, label = ask_json(prompt, max_tokens=2500)
    if not isinstance(raw, dict):
        print("Insights: model gave no usable enrichment; keeping rule-based wording.")
        return []
    by_id = {b["id"]: b for b in bugs}
    for item in raw.get("bugs") or []:
        b = by_id.get(item.get("id")) if isinstance(item, dict) else None
        if b:
            if str(item.get("title") or "").strip():
                b["title"] = str(item["title"]).strip()[:100]
            if str(item.get("suggested_fix") or "").strip():
                b["suggested_fix"] = str(item["suggested_fix"]).strip()[:300]
            b["source"] = label
    return [{"kind": "info", "text": str(o).strip()[:300], "source": label}
            for o in (raw.get("observations") or [])[:4] if isinstance(o, str) and o.strip()]


# ----------------------------------------------------------------------------- observations
def build_observations(model, bugs, outcomes):
    obs = []
    errs = _json("test_errors.json") or {}
    s = errs.get("summary") or {}
    total, failed = s.get("total", 0), s.get("failed", 0)
    if total:
        rate = 100 * (total - failed) / total
        obs.append({"kind": "good" if failed == 0 else "warn",
                    "text": f"{total - failed} of {total} generated tests passed ({rate:.0f}%).", "source": "rules"})
    for sev in ("critical", "high"):
        n = sum(1 for b in bugs if b["severity"] == sev)
        if n:
            obs.append({"kind": "bad", "text": f"{n} {sev}-severity defect(s) detected; fix these first.", "source": "rules"})
    weak = [f["name"] for f in model.get("fields", []) if _num(f.get("confidence"), 1.0) < 0.7]
    if weak:
        obs.append({"kind": "warn", "source": "rules",
                    "text": "Inferred rules have low confidence for: " + ", ".join(weak) +
                            ". Supply an SRS or backend reference to firm these up."})
    failing = sorted(f for f, o in outcomes.items() if o["failed"])
    if failing:
        obs.append({"kind": "warn", "text": "Fields with failing tests: " + ", ".join(failing) + ".", "source": "rules"})
    for path in glob.glob(os.path.join(RESULTS_DIR, "ai_cases_case*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            cases = d.get("cases", []) if isinstance(d, dict) else d
            ai_n = sum(1 for c in cases if c.get("origin") == "ai")
            fixed = sum(1 for c in cases if c.get("corrected_by_rules"))
            if cases:
                obs.append({"kind": "info", "source": "rules",
                            "text": f"{ai_n} of {len(cases)} test cases were AI-generated; "
                                    f"{fixed} AI expectation(s) were corrected by the rule oracle."})
            break
        except (OSError, ValueError, AttributeError):
            continue
    loc = _locust()
    if loc:
        reqs, fails = _num(loc.get("Request Count")), _num(loc.get("Failure Count"))
        p95 = _num(loc.get("95%"), -1)
        if reqs:
            rate = 100 * fails / reqs
            obs.append({"kind": "bad" if rate > 1 else "good", "source": "rules",
                        "text": f"Load test: {int(reqs)} requests, {rate:.1f}% failures"
                                + (f", p95 latency {p95:.0f} ms." if p95 >= 0 else ".")})
    return obs


# ----------------------------------------------------------------------------- output
def to_markdown(rep):
    lines = ["# User stories", f"_Generated {rep['generated_at']} (source: {rep['stories_source']})_", ""]
    for s in rep["user_stories"]:
        lines += [f"## {s['id']} - {s['title']}  [{s['priority']}, {s['status']}]",
                  f"As a {s['as_a']}, I want {s['i_want']}, so that {s['so_that']}.", "", "Acceptance criteria:"]
        lines += [f"- {c}" for c in s["acceptance_criteria"]]
        if s["linked_bugs"]:
            lines.append("Linked defects: " + ", ".join(s["linked_bugs"]))
        lines.append("")
    return "\n".join(lines)


def generate_insights(use_llm=True):
    model = _feature_model()
    outcomes = _field_outcomes()
    bugs = detect_bugs(model)
    observations = build_observations(model, bugs, outcomes)
    if use_llm:
        facts = {"bugs": len(bugs), "fields": [f["name"] for f in model.get("fields", [])]}
        observations += _llm_enrich(bugs, facts)
    stories, stories_source = build_stories(model, use_llm, outcomes, bugs)
    counts = {s: sum(1 for b in bugs if b["severity"] == s) for s in SEVERITIES}
    rep = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "stories_source": stories_source,
           "bug_counts": counts, "bugs": bugs, "observations": observations,
           "user_stories": stories, "llm": llm_info()}
    os.makedirs(RESULTS_DIR, exist_ok=True)
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=2, ensure_ascii=False)
    with open(OUT_MD, "w", encoding="utf-8") as f:
        f.write(to_markdown(rep))
    print(f"Insights: {len(bugs)} bug(s), {len(observations)} observation(s), {len(stories)} user stor(ies) -> {OUT_JSON}")
    return rep


if __name__ == "__main__":
    generate_insights(use_llm="--no-llm" not in sys.argv)
