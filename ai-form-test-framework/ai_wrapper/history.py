"""
Test log history: one JSON line per pipeline run, kept forever in results/history.jsonl.

    py ai_wrapper/history.py            record the latest run (run_all.py does this after insights.py)
    py ai_wrapper/history.py --show     print the recorded runs

Each record holds the totals, the names of the failed tests, the detected bugs (with stable keys) and load-test
numbers, plus what changed since the previous run: bugs that are NEW and bugs that are RESOLVED. The dashboard
(dashboard/build_dashboard.py) renders this as the "Test Run History" section.
Recording is idempotent: re-running without new insights does not add a duplicate row.
"""
import csv
import json
import os
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RESULTS_DIR = os.path.join(ROOT, "results")
HISTORY_PATH = os.path.join(RESULTS_DIR, "history.jsonl")


def _json(name):
    path = os.path.join(RESULTS_DIR, name)
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def load_history():
    rows = []
    if os.path.exists(HISTORY_PATH):
        with open(HISTORY_PATH, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue  # a torn line must never break the dashboard
    return rows


def _bug_key(b):
    return f"{b.get('category', '')}|{','.join(sorted(b.get('fields') or []))}"


def _locust():
    path = os.path.join(RESULTS_DIR, "locust_stats.csv")
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        row = next((r for r in rows if r.get("Name") == "Aggregated"), rows[-1] if rows else None)
        if not row:
            return None
        return {"requests": int(float(row.get("Request Count") or 0)),
                "failures": int(float(row.get("Failure Count") or 0)),
                "p95_ms": float(row.get("95%") or 0)}
    except (OSError, ValueError):
        return None


def record_run():
    insights = _json("insights.json")
    errors = _json("test_errors.json") or {}
    if not insights:
        print("History: no insights.json yet; nothing recorded.")
        return None
    history = load_history()
    stamp = insights.get("generated_at")
    if history and history[-1].get("insights_at") == stamp:
        print("History: this run is already recorded.")
        return history[-1]

    summary = errors.get("summary") or {}
    bugs = insights.get("bugs", [])
    keys = sorted({_bug_key(b) for b in bugs})
    prev_keys = set(history[-1].get("bug_keys", [])) if history else set()
    total, failed = summary.get("total", 0), summary.get("failed", 0)
    record = {
        "run_no": len(history) + 1,
        "recorded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "insights_at": stamp,
        "target_url": errors.get("target_url", ""),
        "mode": errors.get("mode", ""),
        "total": total, "passed": summary.get("passed", 0), "failed": failed,
        "skipped": summary.get("skipped", 0), "duration_s": summary.get("duration_s", 0),
        "pass_rate": round(100 * (total - failed) / total, 1) if total else None,
        "failed_tests": [e.get("test_name", "") for e in errors.get("errors", [])],
        "bug_counts": insights.get("bug_counts", {}),
        "bug_keys": keys,
        "bug_titles": {_bug_key(b): b.get("title", "") for b in bugs},
        "new_bugs": sorted(set(keys) - prev_keys) if history else [],
        "resolved_bugs": sorted(prev_keys - set(keys)),
        "load": _locust(),
        "ai_provider": (insights.get("llm") or {}).get("last_model") or (insights.get("llm") or {}).get("provider"),
    }
    os.makedirs(RESULTS_DIR, exist_ok=True)
    with open(HISTORY_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(f"History: recorded run #{record['run_no']} ({record['passed']}/{total} passed, "
          f"{len(record['new_bugs'])} new / {len(record['resolved_bugs'])} resolved bug(s)) -> {HISTORY_PATH}")
    return record


def show():
    for r in load_history():
        print(f"#{r['run_no']:<3} {r['recorded_at']}  {r['passed']}/{r['total']} passed  "
              f"bugs={sum((r.get('bug_counts') or {}).values())}  +{len(r['new_bugs'])} -{len(r['resolved_bugs'])}")


if __name__ == "__main__":
    show() if "--show" in sys.argv else record_run()
