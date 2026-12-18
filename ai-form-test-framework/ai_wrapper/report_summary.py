"""
AI run report: an executive summary of the latest test run, written for developers.

    py ai_wrapper/report_summary.py [--no-llm]

Inputs  : results/quality.db (pytest runs, failures + their root-cause diagnoses), playwright_results.json,
          locust_stats.csv, ai_cases_case<A|B>.json, the feature model.
Outputs : results/ai_report.json   (read by dashboard/build_dashboard.py)
          results/ai_report.md     (human-readable, paste into a ticket / PR)

Trust model: every NUMBER and the pass/fail VERDICT are computed from the results here, never by the model.
The LLM (OpenRouter free model) only writes the narrative -- headline, risks, recommendations -- from those
facts. If no model is reachable a deterministic narrative is produced, and "narrative_source" says which
one wrote the text, so a report is always produced and always honest about its origin.

If the environment variable AI_REPORT_SINCE ("YYYY-MM-DD HH:MM:SS", set by run_all.py) is present, every
pytest run started since then is included; otherwise only the most recent run.
"""
import csv
import json
import os
import sqlite3
import sys
import time
from collections import Counter, defaultdict

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ai_wrapper.llm_client import ask_json, active_provider, info as llm_info  # noqa: E402

RESULTS_DIR = os.path.join(ROOT, "results")
DB_PATH = os.path.join(RESULTS_DIR, "quality.db")
REPORT_JSON = os.path.join(RESULTS_DIR, "ai_report.json")
REPORT_MD = os.path.join(RESULTS_DIR, "ai_report.md")


def _load_json(name):
    path = os.path.join(RESULTS_DIR, name)
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _first_line(text, n=200):
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    return line[:n]


# --------------------------------------------------------------------------- facts (deterministic)
def _pytest_facts():
    empty = {"total": 0, "passed": 0, "failed": 0, "skipped": 0, "duration_s": 0.0}, {}, []
    if not os.path.exists(DB_PATH):
        return empty
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        since = os.environ.get("AI_REPORT_SINCE")
        if since:
            runs = [r["id"] for r in conn.execute("SELECT id FROM runs WHERE started_at >= ?", (since,))]
        else:
            row = conn.execute("SELECT MAX(id) AS m FROM runs").fetchone()
            runs = [row["m"]] if row and row["m"] else []
        if not runs:
            return empty
        marks = ",".join("?" * len(runs))
        rows = conn.execute(f"SELECT * FROM test_results WHERE run_id IN ({marks})", runs).fetchall()
        dur = conn.execute(f"SELECT COALESCE(SUM(duration_s),0) AS d FROM runs WHERE id IN ({marks})", runs).fetchone()["d"]
        conn.close()
    except sqlite3.Error:
        return empty
    counts = Counter(r["outcome"] for r in rows)
    totals = {"total": len(rows), "passed": counts["passed"], "failed": counts["failed"],
              "skipped": counts["skipped"], "duration_s": round(dur, 2)}
    layers = defaultdict(lambda: {"passed": 0, "failed": 0, "skipped": 0})
    failures = []
    for r in rows:
        layers[r["layer"] or "unknown"][r["outcome"]] += 1
        if r["outcome"] == "failed":
            failures.append({"test": r["name"], "intent": (r["intent"] or "")[:160],
                             "fields": r["target_fields"] or "", "error": _first_line(r["error"]),
                             "diagnosis": (r["diagnosis"] or "")[:300],
                             "diagnosed_by": r["diagnosis_provider"] or ""})
    return totals, dict(layers), failures


def _locust_facts():
    path = os.path.join(RESULTS_DIR, "locust_stats.csv")
    try:
        with open(path, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    except OSError:
        return None
    row = next((r for r in rows if r.get("Name") == "Aggregated"), rows[-1] if rows else None)
    if not row:
        return None

    def num(key):
        try:
            return float(row.get(key) or 0)
        except ValueError:
            return 0.0
    return {"requests": int(num("Request Count")), "failures": int(num("Failure Count")),
            "median_ms": num("Median Response Time"), "avg_ms": round(num("Average Response Time"), 1),
            "rps": round(num("Requests/s"), 1)}


def collect_facts() -> dict:
    model = _load_json("feature_model_caseA.json") or _load_json("feature_model_caseB.json") or {}
    totals, layers, failures = _pytest_facts()
    pw = _load_json("playwright_results.json") or []
    perf = _locust_facts()
    case = model.get("case")
    ai_doc = _load_json(f"ai_cases_case{case}.json") if case else None

    failing_fields = Counter()
    for f in failures:
        for name in [x.strip() for x in f["fields"].split(",") if x.strip()]:
            failing_fields[name] += 1

    facts = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "case": case,
        "target": model.get("source_url"),
        "fields": [f.get("name") for f in model.get("fields", [])],
        "tests": totals,
        "by_layer": layers,
        "functional": {"passed": sum(1 for r in pw if r.get("passed")), "total": len(pw),
                       "failed": [r.get("test") for r in pw if not r.get("passed")][:10]},
        "performance": perf,
        "failing_fields": dict(failing_fields.most_common(10)),
        "failures": failures[:15],
        "ai_cases": ({"source": ai_doc.get("source"), "llm": ai_doc.get("llm"), **ai_doc.get("stats", {})}
                     if ai_doc else None),
    }
    return facts


def verdict_for(facts: dict) -> str:
    t, fn, perf = facts["tests"], facts["functional"], facts["performance"]
    if t["total"] == 0 and fn["total"] == 0:
        return "no_data"
    if t["failed"] or fn["total"] - fn["passed"] or (perf and perf["failures"]):
        return "fail"
    return "pass"


# --------------------------------------------------------------------------- narrative
def deterministic_narrative(facts: dict, verdict: str) -> dict:
    t, fn, perf = facts["tests"], facts["functional"], facts["performance"]
    if verdict == "no_data":
        return {"headline": "No test results found for this run.",
                "summary": "Nothing was recorded in results/quality.db or playwright_results.json. "
                           "Run the pipeline (py run_all.py) and generate the report again.",
                "key_risks": [], "recommendations": ["Run py run_all.py against a running target form."]}
    if verdict == "pass":
        return {"headline": f"All {t['total']} automated checks passed.",
                "summary": f"{t['passed']} of {t['total']} pytest checks and {fn['passed']} of {fn['total']} functional "
                           f"checks passed with no load-test failures.",
                "key_risks": [], "recommendations": ["Keep the generated suite in CI to catch regressions."]}
    risks = []
    for name, n in list(facts["failing_fields"].items())[:4]:
        examples = [f for f in facts["failures"] if name in f["fields"]][:1]
        detail = (examples[0]["diagnosis"] or examples[0]["error"]) if examples else "See failing tests."
        risks.append({"title": f"{n} failing check(s) on '{name}'", "detail": detail})
    if perf and perf["failures"]:
        risks.append({"title": "Failures under load",
                      "detail": f"{perf['failures']} of {perf['requests']} load-test requests failed."})
    return {"headline": f"{t['failed']} of {t['total']} pytest checks failed"
                        + (f" and {len(fn['failed'])} functional check(s) failed." if fn["failed"] else "."),
            "summary": "Validation behaviour of the form differs from the specification for the fields listed below. "
                       "The per-test diagnoses in the dashboard give the likely root cause of each failure.",
            "key_risks": risks,
            "recommendations": ["Fix the failing validations starting with the fields listed above.",
                                "Re-run the pipeline to confirm the fixes."]}


SYSTEM = ("You are a QA lead writing the executive summary of an automated web-form test run for developers. "
          "Use ONLY the facts provided; never invent numbers, fields or tests. Reply with ONE JSON object.")


def _llm_prompt(facts: dict, verdict: str) -> str:
    compact = json.dumps({**facts, "verdict": verdict}, ensure_ascii=False, separators=(",", ":"))[:7000]
    return ("Facts about the run (JSON):\n" + compact + "\n\n"
            "Write the summary as JSON with exactly these keys:\n"
            '{"headline":"<one sentence, max 120 chars>","summary":"<2-4 sentences>",'
            '"key_risks":[{"title":"<short>","detail":"<one or two sentences>"}],'
            '"recommendations":["<concrete next step>"]}\n'
            "At most 4 key_risks and 5 recommendations. Group failures by cause and mention the affected fields. "
            "The verdict is already decided (" + verdict + "); do not contradict it. "
            "AI-suggested test cases whose expectation the rules could not confirm may be wrong: say so when "
            "they are the failing ones.")


def _clean_narrative(raw, fallback: dict) -> dict:
    if not isinstance(raw, dict):
        return fallback
    out = {"headline": str(raw.get("headline") or "").strip()[:160] or fallback["headline"],
           "summary": str(raw.get("summary") or "").strip()[:900] or fallback["summary"]}
    risks = []
    for r in (raw.get("key_risks") or [])[:4]:
        if isinstance(r, dict) and r.get("title"):
            risks.append({"title": str(r["title"])[:120], "detail": str(r.get("detail") or "")[:300]})
    recs = [str(x)[:240] for x in (raw.get("recommendations") or [])[:5] if isinstance(x, str) and x.strip()]
    out["key_risks"] = risks if (risks or not fallback["key_risks"]) else fallback["key_risks"]
    out["recommendations"] = recs or fallback["recommendations"]
    return out


# --------------------------------------------------------------------------- output
def to_markdown(report: dict) -> str:
    f, n = report["facts"], report["narrative"]
    t = f["tests"]
    lines = [f"# AI Test Report - {report['verdict'].upper()}", "",
             f"*{f['generated_at']} - Case {f['case']} - {f.get('target') or 'target n/a'}*", "",
             f"**{n['headline']}**", "", n["summary"], "",
             "| Metric | Value |", "|---|---|",
             f"| Pytest checks | {t['passed']} passed / {t['failed']} failed / {t['skipped']} skipped (of {t['total']}) |",
             f"| Functional checks | {f['functional']['passed']} / {f['functional']['total']} passed |"]
    if f["performance"]:
        p = f["performance"]
        lines.append(f"| Load test | {p['requests']} requests, {p['failures']} failures, "
                     f"median {p['median_ms']:.0f} ms, {p['rps']} req/s |")
    if f["ai_cases"]:
        a = f["ai_cases"]
        lines.append(f"| AI-generated cases | {a.get('total', 0)} ({a.get('from_ai', 0)} from the model, "
                     f"{a.get('corrected_by_rules', 0)} expectations corrected by rules) |")
    if n["key_risks"]:
        lines += ["", "## Key risks"] + [f"- **{r['title']}** - {r['detail']}" for r in n["key_risks"]]
    if n["recommendations"]:
        lines += ["", "## Recommendations"] + [f"{i}. {r}" for i, r in enumerate(n["recommendations"], 1)]
    if f["failures"]:
        lines += ["", "## Failing tests", "", "| Test | Fields | Diagnosis |", "|---|---|---|"]
        for x in f["failures"]:
            cell = (x["diagnosis"] or x["error"]).replace("|", "/").replace("\n", " ")
            lines.append(f"| {x['test']} | {x['fields']} | {cell} |")
    lines += ["", f"_Narrative written by: {report['narrative_source']}. Counts and verdict are computed from the "
              f"results, not by the model._", ""]
    return "\n".join(lines)


def generate_report(use_llm: bool = True) -> dict:
    facts = collect_facts()
    verdict = verdict_for(facts)
    narrative = deterministic_narrative(facts, verdict)
    source = "rule_based"
    if use_llm and verdict != "no_data" and active_provider() != "none":
        raw, label = ask_json(_llm_prompt(facts, verdict), SYSTEM, max_tokens=2500)
        if isinstance(raw, dict) and raw.get("headline"):
            narrative, source = _clean_narrative(raw, narrative), label
        else:
            print("AI report: model gave no usable summary; using the rule-based narrative.")
    report = {"generated_at": facts["generated_at"], "verdict": verdict, "narrative_source": source,
              "narrative": narrative, "facts": facts, "llm": llm_info()}
    os.makedirs(RESULTS_DIR, exist_ok=True)
    with open(REPORT_JSON, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    with open(REPORT_MD, "w", encoding="utf-8") as f:
        f.write(to_markdown(report))
    print(f"AI report ({verdict}, narrative: {source}) -> {REPORT_MD}")
    return report


if __name__ == "__main__":
    generate_report(use_llm="--no-llm" not in sys.argv)
