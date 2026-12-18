"""Self-tests for the tester.  python -m pytest tests -q   (browser tests need the Chromium from `playwright install`)."""
import sys
import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "sample_app"))
from webtester.cases import field_cases, valid_value  # noqa: E402
from webtester.engine import Session, classify  # noqa: E402
from webtester.spec import load_rules  # noqa: E402

FIELDS = ["full_name", "email", "age", "password", "phone"]


def test_srs_rules_match_the_document():
    r = load_rules(ROOT / "srs/registration_srs.md", FIELDS)
    assert (r["age"]["min"], r["age"]["max"]) == (18, 100)
    assert (r["full_name"]["min_len"], r["full_name"]["max_len"]) == (2, 50)
    assert (r["phone"]["min_digits"], r["phone"]["required"]) == (10, False)


def test_table_columns_are_read_by_header():
    r = load_rules(ROOT / "srs/buggy_form_srs.md", ["username", "password"])
    assert r["password"]["type"] == "password" and r["password"]["min_len"] == 8
    assert r["username"]["pattern"] == "^[a-zA-Z0-9_]{3,20}$"


def test_python_reference_is_not_executed(tmp_path):
    f = tmp_path / "r.py"
    f.write_text("raise SystemExit('executed')\nVALIDATION_RULES = {'age': {'min': 1}}")
    assert load_rules(f, ["age"]) == {"age": {"min": 1}}


def test_boundary_values():
    field = {"name": "age", "tag": "input", "type": "number"}
    values = {v: e for _, _, v, e in field_cases(field, {"type": "number", "min": 18, "max": 100, "required": True})}
    assert values == {"": "reject", "17": "reject", "18": "accept", "100": "accept", "101": "reject", "abc": "reject"}
    assert valid_value(field, {"type": "number", "min": 18, "max": 100}) == "59"


@pytest.mark.parametrize("status,body,verdict", [
    (201, '{"status":"ok"}', "accept"), (200, '{"success":false}', "reject"), (422, "{}", "reject"),
    (500, "", "error"), (403, "", None)])
def test_server_verdicts(status, body, verdict):
    assert classify(status, "application/json", body) == verdict


@pytest.fixture(scope="module")
def site():
    from app import app
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


LEVELS = ("unit", "functional", "api", "security", "accessibility")


def failures(report):
    return {(r["level"], r["field"]) for r in report["results"] if r["status"] in ("failed", "error")}


def test_finds_only_the_known_gaps_in_the_good_form(site):
    rep = Session(site + "/", ROOT / "srs/registration_srs.md", LEVELS).run()
    assert failures(rep) == {("unit", "full_name"), ("api", "full_name")}


def test_finds_the_500_defect_and_stays_honest(site):
    rep = Session(site + "/buggy-form", ROOT / "srs/buggy_form_srs.md", LEVELS).run()
    assert ("functional", "") in failures(rep)
    assert not any(r["status"] == "passed" for r in rep["results"]
                   if r["level"] == "functional" and r["technique"] == "Required")


def test_black_box_passes_the_good_form(site):
    assert Session(site + "/", levels=LEVELS).run()["summary"]["failed"] == 0


def test_faker_values_obey_the_rules_and_are_reproducible():
    from webtester.data import make_fake
    rules = load_rules(ROOT / "srs/registration_srs.md", FIELDS)
    def build(seed):
        fake = make_fake(seed)
        return {n: valid_value({"name": n, "tag": "input", "type": "text"}, {**r}, fake) for n, r in rules.items()}
    first = build(7)
    assert first == build(7)                      # same seed, same data
    assert first != build(8)                      # different seed, different data
    assert "@" in first["email"] and first["full_name"].replace(" ", "").isalpha()
    assert 8 <= len(first["password"]) <= 64 and 10 <= len(first["phone"]) <= 13


def test_load_test_runs_through_locust(site):
    rep = Session(site + "/", ROOT / "srs/registration_srs.md", ("performance",), load_users=2, load_seconds=3).run()
    load = rep["performance"]["load"]
    assert load["requests"] > 0 and load["error_pct"] == 0 and load["p95"] >= load["p50"]
    run_dir = ROOT / "results" / "runs" / rep["id"]
    assert (run_dir / "locustfile.py").is_file() and (run_dir / "locust_stats.csv").is_file()


# ---- page elements, inputs/outputs, dashboard, history ------------------------------------------------

@pytest.fixture(scope="module")
def defect_site():
    import functools
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    handler = functools.partial(Quiet, directory=str(ROOT / "tests" / "defect_page"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/index.html"
    server.shutdown()


@pytest.fixture(scope="module")
def defect_report(defect_site):
    return Session(defect_site, levels=("elements",)).run()


def test_element_checks_find_every_planted_page_defect(defect_report):
    failed = {r["title"] for r in defect_report["results"] if r["status"] == "failed"}
    for expected in ("No script errors in the browser console", "Images load (none broken)",
                     "Images have alt text", "Buttons have an accessible name", "Element ids are unique",
                     "Every <label for> points to an existing control", "Page has a <title>",
                     "Internal links are not broken", "No horizontal scrolling at phone width (375 px)"):
        assert expected in failed, expected


def test_element_checks_stay_quiet_on_a_clean_check(defect_report):
    ok = {r["title"] for r in defect_report["results"] if r["status"] == "passed"}
    assert "No failed network requests during load" in ok


def test_every_result_records_inputs_and_outputs(site):
    rep = Session(site + "/", ROOT / "srs/registration_srs.md", ("unit", "functional", "api")).run()
    for r in rep["results"]:
        assert r["inputs"] and r["outputs"], r["id"]
    api = next(r for r in rep["results"] if r["level"] == "api")
    assert "status" in api["outputs"] and api["inputs"]["email"]


def test_inspect_filters_by_test_and_status(defect_report):
    from webtester.report import inspect
    one = inspect(defect_report, "tc002")
    assert one.startswith("TC002") and "INPUTS ENTERED" in one and "OUTPUTS RECEIVED" in one
    assert inspect(defect_report, status="nothing") == "No matching tests."


def test_dashboard_run_log_and_history(defect_report, tmp_path):
    import json
    from webtester import dashboard, history
    d = tmp_path / "20260101-000000-aaaa"
    d.mkdir()
    old = json.loads(json.dumps(defect_report))
    old["id"], old["results"] = "20260101-000000-aaaa", old["results"][:6]
    old["summary"] = {"total": 6, "passed": 6, "failed": 0, "inconclusive": 0, "error": 0}
    (d / "report.json").write_text(json.dumps(old), encoding="utf-8")
    cur = json.loads(json.dumps(defect_report))
    cur["id"] = "20260102-000000-bbbb"
    (tmp_path / cur["id"]).mkdir()
    (tmp_path / cur["id"] / "run.log").write_text("hello log line", encoding="utf-8")
    (tmp_path / cur["id"] / "report.json").write_text(json.dumps(cur), encoding="utf-8")
    page = dashboard.build(cur, tmp_path / cur["id"], tmp_path)
    assert page.count('class="bug sev-') == cur["summary"]["failed"] + cur["summary"]["error"]
    assert "hello log line" in page and "--seed" in page and "NEW" in page
    assert "<script src=" not in page                       # self-contained: opens offline
    assert history.diff(old, cur)["new"] and not history.diff(cur, cur)["new"]
    assert "20260102-000000-bbbb" in dashboard.build_index(tmp_path)
    assert history.archive(tmp_path / cur["id"], tmp_path / "zips").exists()


def test_run_folder_gets_log_inputs_outputs_and_dashboard(defect_report):
    from webtester.engine import RUNS
    names = {p.name for p in (RUNS / defect_report["id"]).iterdir()}
    assert {"report.json", "run.log", "tests_io.txt", "dashboard.html"} <= names


def test_load_test_lasts_the_requested_time_from_load_start(site, tmp_path):
    """Locust's --run-time counts from process start; a slow start used to leave a 3 s test with ~0 s of load."""
    import time
    from webtester.load import run_locust
    cfg = dict(host=site, path="/submit", method="POST", send_as="data", payload={"full_name": "Ann Lee"},
               vary={}, cookies={})
    t = time.time()
    load = run_locust(cfg, 2, 3, tmp_path)
    assert load["requests"] >= 8, load      # 2 users x ~5 req/s x 3 s, with generous slack
    assert time.time() - t < 3 + 30


def test_load_test_with_no_requests_is_reported_not_crashed(tmp_path, monkeypatch):
    """With zero requests Locust writes N/A percentiles; that must give requests=0, not a float() crash."""
    import subprocess
    from webtester import load as load_mod

    def fake_run(cmd, cwd, **kw):
        (cwd / "locust_stats.csv").write_text(
            "Type,Name,Request Count,Failure Count,Median Response Time,Average Response Time,Min Response Time,"
            "Max Response Time,Average Content Size,Requests/s,Failures/s,50%,66%,75%,80%,90%,95%,98%,99%,99.9%,"
            "99.99%,100%\n,Aggregated,0,0,0,0.0,0,0,0,0.0,0.0,N/A,N/A,N/A,N/A,N/A,N/A,N/A,N/A,N/A,N/A,N/A\n",
            encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(load_mod.subprocess, "run", fake_run)
    out = load_mod.run_locust({"host": "http://x", "path": "/", "method": "GET", "send_as": "params",
                               "payload": {}, "vary": {}, "cookies": {}}, 2, 3, tmp_path)
    assert out["requests"] == 0 and out["p95"] == 0


# ---- plain-English scenarios (scenario.py, ai.py, observe.py) -------------------------------------------

SCENARIOS = """
Background:
  open the form

@smoke @signup
Scenario: Valid registration is accepted
  Severity: critical
  fill "Full Name" with {valid}
  fill "Email" with {valid}
  fill "Age" with {valid}
  fill "Password" with {valid}
  click "Create Account"
  expect the response is accepted
  expect the page shows "Registration successful"

Scenario Outline: Age boundaries
  Tags: boundary
  fill "Age" with "<age>"
  expect "Age" is <state>
Examples:
  | age | state   |
  | 17  | invalid |
  | 18  | valid   |
  | 100 | valid   |
  | 101 | invalid |

Scenario: Deliberately failing check
  fill "Age" with 30
  expect the page shows "no such text"
"""


def scenario_results(rep):
    return {r["title"]: r for r in rep["results"] if r["level"] == "scenario"}


def test_scenario_text_is_parsed_into_outlines_backgrounds_and_tags():
    from webtester import scenario
    found, problems = scenario.load_text(SCENARIOS)
    assert not problems
    assert len(found) == 1 + 4 + 1                              # the outline becomes one scenario per Examples row
    assert all(sc.steps[0].kind == "open" for sc in found)      # Background steps come first
    assert found[0].tags == {"smoke", "signup"} and found[1].tags == {"boundary"}
    assert [s.text for s in found[1].steps][-1] == 'expect "Age" is invalid'
    assert [sc.name for sc in scenario.select(found, "@smoke")] == ["Valid registration is accepted"]
    _, bad = scenario.load_text("Scenario Outline: x\n  fill \"Age\" with \"<a>\"\n")
    assert bad and "Examples" in bad[0][1]


def test_scenarios_run_with_outlines_tags_and_retries(site):
    rep = Session(site + "/", scenarios=SCENARIOS, retries=1).run()
    got = scenario_results(rep)
    assert rep["levels"] == ["scenario"]
    assert got["Valid registration is accepted"]["status"] == "passed"
    boundaries = [r for t, r in got.items() if t.startswith("Age boundaries")]
    assert len(boundaries) == 4 and all(r["status"] == "passed" for r in boundaries)
    bad = got["Deliberately failing check"]
    assert bad["status"] == "failed" and "1 retry used" in bad["outputs"]["retries"]
    assert got["Valid registration is accepted"]["outputs"]["tags"] == "signup, smoke"


def test_grep_selects_scenarios_by_tag(site):
    rep = Session(site + "/", scenarios=SCENARIOS, grep="@smoke").run()
    assert list(scenario_results(rep)) == ["Valid registration is accepted"]


def test_check_helper_runs_inline_scenarios(site):
    import webtester
    rep = webtester.check(site + "/", 'Scenario: Young is rejected\n  fill "Age" with 17\n  expect "Age" is invalid\n')
    assert rep["summary"]["passed"] == 1 and rep["summary"]["failed"] == 0


def test_ai_decisions_are_cached_and_reused(site, monkeypatch, tmp_path):
    import json
    from webtester import ai
    asked = []

    def fake_model(prompt, system, max_tokens):
        asked.append(prompt)
        return json.dumps({"step": 'fill "Full Name" with "Ann Lee"'}), "fake"
    monkeypatch.setattr(ai, "complete_fn", fake_model)
    monkeypatch.setattr(ai, "cache_file", tmp_path / "ai_cache.json")
    text = 'Scenario: Free-form step\n  put Ann Lee into the name box\n  expect "Full Name" has value "Ann Lee"\n'
    first = Session(site + "/", scenarios=text, use_ai=True).run()
    assert first["summary"]["passed"] == 1 and len(asked) == 1 and ai.stats == {"calls": 1, "cached": 0}
    second = Session(site + "/", scenarios=text, use_ai=True).run()
    assert second["summary"]["passed"] == 1 and len(asked) == 1 and ai.stats == {"calls": 0, "cached": 1}
    third = Session(site + "/", scenarios=text, use_ai=True, use_cache=False).run()
    assert third["summary"]["passed"] == 1 and len(asked) == 2


def test_observe_and_generated_scenarios(site):
    from webtester import observe, scenario
    s = Session(site + "/")
    seen = s.read_only(observe.describe)
    assert '"Full Name"' in seen and '"Phone"' in seen and "Create Account" in seen and "required" in seen
    starter = Session(site + "/").read_only(scenario.generate)
    found, problems = scenario.load_text(starter)
    assert not problems and len(found) >= 2
    assert 'fill "Full Name" with {valid}' in starter


def _row(tid, level, field, status, expected, actual, out=None, sev="critical"):
    return dict(id=tid, level=level, field=field, title=f"{field} check", technique="", expected=expected, actual=actual,
                status=status, severity=sev if status == "failed" else "", ms=1, screenshot=None, requirement="HTML",
                inputs={field: "x"}, outputs=out)


def _synthetic_report():
    rows = [_row("TC001", "unit", "age", "passed", "reject", "browser would reject"),
            _row("TC002", "api", "age", "failed", "reject", "HTTP 200", {"status": 200}),
            _row("TC003", "security", "email", "failed", "safe handling", "HTTP 500", {"status": 500})]
    return dict(id="20260102-000000-bbbb", url="http://x/", mode="Black-box", srs=None, started="2026-01-02 00:00:00",
                duration_s=1, warnings=[], fields=[], performance={}, data_seed=1, levels=["unit", "api", "security"],
                summary={"total": 3, "passed": 1, "failed": 2, "inconclusive": 0, "error": 0}, results=rows)


def test_ai_case_expectations_come_from_the_rules_not_the_ai():
    from webtester.ai_cases import normalise, oracle
    age = {"name": "age", "tag": "input", "type": "number", "label": "Age"}
    rules = {"age": {"type": "number", "min": 18, "max": 65, "required": True}}
    assert oracle(age, rules["age"], "007") == "reject" and oracle(age, rules["age"], "30") == "accept"
    assert oracle(age, rules["age"], "30.5") is None and oracle(age, rules["age"], "") == "reject"
    raw = [{"field": "age", "value": "007", "expect": "accept"}, {"field": "age", "value": "1e1"},
           {"field": "ghost", "value": "x"}, {"field": "age", "value": 5}, "junk"]
    cases = normalise(raw, [age], rules)
    assert [(c["value"], c["expect"]) for c in cases] == [("007", "reject"), ("1e1", "reject")]


def test_insights_find_server_gaps_and_crashes_and_keep_ai_in_its_lane(monkeypatch, tmp_path):
    import json
    from webtester import ai, dashboard, insights
    rep = _synthetic_report()
    seen = []

    def fake_model(prompt, system, max_tokens):
        seen.append(prompt)
        return json.dumps({"summary": "Server skips validation.", "observations": [
            {"title": "Missing server checks", "detail": "d", "severity": "major", "tests": ["TC002", "TC999"]}],
            "bugs": [{"id": "TC002", "cause": "no server rule", "fix": "validate"}, {"id": "TC999", "cause": "x", "fix": "y"}]}), "fake-model"
    monkeypatch.setattr(ai, "complete_fn", fake_model)
    monkeypatch.setattr(ai, "cache_file", tmp_path / "ai_cache.json")
    off = insights.analyze(rep, None, False)
    assert not off["ai"]["used"] and not seen
    titles = [o["title"] for o in off["observations"]]
    assert "The server crashed on some input" in titles and any("does not enforce" in t for t in titles)
    on = insights.analyze(rep, None, True)
    assert on["ai"] == {"used": True, "model": "fake-model", "error": None} and on["summary"]
    assert list(on["bug_notes"]) == ["TC002"]
    ai_obs = [o for o in on["observations"] if o["source"] == "ai"]
    assert ai_obs and ai_obs[0]["tests"] == ["TC002"]
    assert "typed" not in seen[0] and rep["summary"]["failed"] == 2
    rep["insights"] = on
    page = dashboard.build(rep, tmp_path, tmp_path)
    assert "Observations and bug detection" in page and "Likely cause" in page and "fake-model" in page


def test_ai_cases_level_runs_against_the_sample_app(site, monkeypatch, tmp_path):
    import json
    from webtester import ai
    cases = {"cases": [{"field": "full_name", "value": "Jos\u00e9 O'Brien", "why": "accents"},
                       {"field": "email", "value": "QA+Tag@Example.com", "why": "plus address"}]}
    monkeypatch.setattr(ai, "complete_fn", lambda p, s, m: (json.dumps(cases), "fake-model"))
    monkeypatch.setattr(ai, "cache_file", tmp_path / "ai_cache.json")
    rep = Session(site + "/", ROOT / "srs/registration_srs.md", ("ai_cases",)).run()
    mine = [r for r in rep["results"] if r["level"] == "ai_cases"]
    assert len(mine) == 2 and all(r["status"] in ("passed", "failed") for r in mine)
    assert any("AI edge cases: 2" in w for w in rep["warnings"]) and "insights" in rep
