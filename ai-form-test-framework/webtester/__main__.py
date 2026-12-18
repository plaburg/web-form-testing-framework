"""CI entry point:  python -m webtester URL [--srs FILE] [--junit out.xml]"""
import argparse
import json
import sys
from pathlib import Path

from .engine import ALL_LEVELS, LEVELS, RUNS, Session, is_local
from . import dashboard, history, insights, observe, scenario
from .report import inspect, junit
from .summary import plain_summary


def main():
    ap = argparse.ArgumentParser(prog="webtester")
    ap.add_argument("url", nargs="?")
    ap.add_argument("--inspect", metavar="RUN", help="show inputs/outputs of a saved run (id or report.json path); no URL needed")
    ap.add_argument("--seed", type=int, help="reuse a run's data seed to regenerate the same test data")
    ap.add_argument("--dashboard", metavar="RUN", help="(re)build the bug dashboard of a saved run, or 'index' for all runs")
    ap.add_argument("--history", nargs="?", const="", metavar="URL_PART", help="list saved runs, optionally filtered by URL")
    ap.add_argument("--archive", metavar="RUN", help="zip a saved run (report, log, dashboard, screenshots) into results/archive/")
    ap.add_argument("--test", help="with --inspect: only this test id, e.g. TC007")
    ap.add_argument("--status", help="with --inspect: only this status, e.g. failed")
    ap.add_argument("--srs", help="requirements file; omit for black-box testing")
    ap.add_argument("--levels", help="comma list of: " + ", ".join(ALL_LEVELS) + " (default: all but scenario; "
                    "with --scenarios and no --levels, only the scenarios run)")
    ap.add_argument("--scenarios", nargs="+", metavar="PATH", help="plain-English scenario file(s) or folder(s) to run")
    ap.add_argument("--ai", action="store_true", help="turn on AI (OpenRouter free models via OPENROUTER_API_KEY in .env): reads free-form steps, judges plain-English expectations, and adds AI bug analysis to the dashboard")
    ap.add_argument("--ai-cases", action="store_true", help="also run AI-generated edge cases (level ai_cases; AI proposes inputs, the rules judge them)")
    ap.add_argument("--insights", metavar="RUN", help="(re)run the AI bug analysis of a saved run and rebuild its dashboard")
    ap.add_argument("--no-cache", action="store_true", help="do not reuse earlier AI decisions (results/ai_cache.json)")
    ap.add_argument("--grep", metavar="WORDS", help="run only scenarios whose name or @tag contains one of these comma-separated words")
    ap.add_argument("--retries", type=int, default=0, metavar="N", help="re-run a failed scenario up to N times (a pass on retry is reported as flaky)")
    ap.add_argument("--observe", action="store_true", help="show the fields, buttons and rules the tool sees, then exit (nothing is submitted)")
    ap.add_argument("--gen-scenarios", metavar="FILE", help="write starter plain-English scenarios for the form at URL, then exit")
    ap.add_argument("--users", type=int, default=10)
    ap.add_argument("--seconds", type=int, default=10)
    ap.add_argument("--junit")
    ap.add_argument("--authorized", action="store_true", help="confirm you may test a non-local site")
    a = ap.parse_args()
    if a.history is not None:
        print(history.table(RUNS, a.history))
        return
    if a.archive:
        print(history.archive(RUNS / a.archive, RUNS.parent / "archive"))
        return
    if a.insights:
        print(insights.refresh(a.insights, RUNS, True))
        return
    if a.dashboard:
        if a.dashboard == "index":
            out = RUNS.parent / "history.html"
            out.write_text(dashboard.build_index(RUNS), encoding="utf-8")
        else:
            out = RUNS / a.dashboard / "dashboard.html"
            rep = json.loads((RUNS / a.dashboard / "report.json").read_text(encoding="utf-8"))
            out.write_text(dashboard.build(rep, out.parent, RUNS), encoding="utf-8")
        print(out)
        return
    if a.inspect:
        p = Path(a.inspect)
        p = p if p.suffix == ".json" else RUNS / a.inspect / "report.json"
        print(inspect(json.loads(p.read_text(encoding="utf-8")), a.test, a.status))
        return
    if not a.url:
        ap.error("a URL is required unless --inspect is used")
    if not is_local(a.url) and not a.authorized:
        ap.error("non-local target: add --authorized if you have permission to submit test data to it")
    levels = a.levels.split(",") if a.levels else ["scenario"] if a.scenarios else list(LEVELS)
    if a.ai_cases and "ai_cases" not in levels:
        levels.append("ai_cases")
    bad = [l for l in levels if l not in ALL_LEVELS]
    if bad:
        ap.error("unknown level(s): " + ", ".join(bad) + "; choose from " + ", ".join(ALL_LEVELS))
    if "scenario" in levels and not a.scenarios:
        ap.error("the scenario level needs --scenarios FILE_OR_FOLDER")
    s = Session(a.url, a.srs, levels, a.users, a.seconds, progress=print, seed=a.seed, scenarios=a.scenarios,
                use_ai=a.ai, retries=a.retries, grep=a.grep, use_cache=not a.no_cache)
    if a.observe or a.gen_scenarios:
        try:
            if a.observe:
                print(s.read_only(observe.describe))
            if a.gen_scenarios:
                Path(a.gen_scenarios).write_text(s.read_only(scenario.generate), encoding="utf-8")
                print("Wrote starter scenarios to", a.gen_scenarios)
        except Exception as e:
            sys.exit(f"Could not read the page: {str(e).splitlines()[0]}")
        return
    try:
        rep = s.run()
    except Exception as e:
        sys.exit(f"Run failed: {str(e).splitlines()[0]}")
    for w in rep["warnings"]:
        print("NOTE:", w)
    print(rep["summary"], "->", s.dir)
    text = plain_summary(rep)
    (s.dir / "summary.txt").write_text(text, encoding="utf-8")
    print("\n" + text)
    if a.junit:
        Path(a.junit).write_text(junit(rep), encoding="utf-8")
    sys.exit(1 if rep["summary"]["failed"] or rep["summary"]["error"] else 0)


if __name__ == "__main__":
    main()
