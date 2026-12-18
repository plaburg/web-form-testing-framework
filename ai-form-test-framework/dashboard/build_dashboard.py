"""
Aggregates results/*.json (Playwright, pytest, Locust CSV stats) into one
unified HTML dashboard: pass/fail counts per layer, inferred-constraint
confidence (Case B), and performance metrics (RPS, latency, failure rate).
"""
import csv
import html
import json
import os

RESULTS_DIR = os.path.join(os.path.dirname(__file__), "..", "results")
OUT_PATH = os.path.join(os.path.dirname(__file__), "dashboard.html")


def safe_load_json(name):
    path = os.path.join(RESULTS_DIR, name)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_locust_stats():
    path = os.path.join(RESULTS_DIR, "locust_stats.csv")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        if row.get("Name") == "Aggregated":
            return row
    return rows[-1] if rows else None


def ai_analysis_block():
    """HTML for the AI Analysis section from results/ai_report.json (written by ai_wrapper/report_summary.py).
    Everything that came from the model or from test output is HTML-escaped."""
    rep = safe_load_json("ai_report.json")
    if not rep:
        return ("<section><h2>AI Analysis</h2><p>No AI report yet. Run <code>py ai_wrapper/report_summary.py</code> "
                "(run_all.py does this automatically).</p></section>")
    e = html.escape
    n, facts = rep.get("narrative", {}), rep.get("facts", {})
    verdict = rep.get("verdict", "no_data")
    color = {"pass": "#16a34a", "fail": "#dc2626"}.get(verdict, "#94a3b8")
    risks = "".join(f"<li><b>{e(r.get('title', ''))}</b> &mdash; {e(r.get('detail', ''))}</li>"
                    for r in n.get("key_risks", []))
    recs = "".join(f"<li>{e(r)}</li>" for r in n.get("recommendations", []))
    risks_html = f"<h3>Key risks</h3><ul>{risks}</ul>" if risks else ""
    recs_html = f"<h3>Recommendations</h3><ol>{recs}</ol>" if recs else ""
    cases = facts.get("ai_cases")
    cases_html = ""
    if cases:
        cases_html = (f"<p class='ai-meta'>AI-generated test cases: {cases.get('total', 0)} total, "
                      f"{cases.get('from_ai', 0)} proposed by the model, "
                      f"{cases.get('corrected_by_rules', 0)} model expectations corrected by the rule oracle, "
                      f"{cases.get('ai_expectation_only', 0)} still resting on the model's judgement alone.</p>")
    return f"""
  <section>
    <h2>AI Analysis <span class="badge" style="color:{color}">{e(verdict.upper())}</span></h2>
    <p style="font-size:1.1rem;font-weight:600">{e(n.get('headline', ''))}</p>
    <p>{e(n.get('summary', ''))}</p>
    {risks_html}
    {recs_html}
    {cases_html}
    <p class="ai-meta">Narrative by: {e(str(rep.get('narrative_source', 'n/a')))} &middot; {e(rep.get('generated_at', ''))}.
    Counts and verdict are computed from the results, not by the model.</p>
  </section>"""


def insights_block():
    """HTML for User Stories, Bug Detection and Observations from results/insights.json (ai_wrapper/insights.py).
    Everything that came from the model or from test output is HTML-escaped."""
    rep = safe_load_json("insights.json")
    if not rep:
        return ("<section><h2>Bug Detection &amp; Observations</h2><p>No insights yet. Run "
                "<code>py ai_wrapper/insights.py</code> (run_all.py does this automatically).</p></section>")
    e = html.escape
    sev_color = {"critical": "#dc2626", "high": "#f97316", "medium": "#eab308", "low": "#38bdf8"}
    counts = rep.get("bug_counts", {})
    cards = "".join(
        f"<div class='card'><span style='color:{sev_color[s]}'>{int(counts.get(s, 0))}</span><label>{s.title()} bugs</label></div>"
        for s in ("critical", "high", "medium", "low"))
    bug_rows = "".join(
        f"<tr><td>{e(b['id'])}</td>"
        f"<td><span class='sev' style='background:{sev_color.get(b['severity'], '#64748b')}'>{e(b['severity'])}</span></td>"
        f"<td><b>{e(b['title'])}</b><br><span class='ai-meta'>{e(b['summary'])}</span>"
        + (f"<br><span class='ai-meta'>Evidence: {e(', '.join(b['evidence'][:4]))}</span>" if b.get('evidence') else "")
        + f"</td><td>{e(', '.join(b['fields']))}</td><td>{e(b['suggested_fix'])}</td>"
        f"<td class='ai-meta'>{e(b['source'])}</td></tr>"
        for b in rep.get("bugs", [])) or "<tr><td colspan='6'>No bugs detected in this run.</td></tr>"
    icon = {"good": "&#9989;", "warn": "&#9888;&#65039;", "bad": "&#10060;", "info": "&#8505;&#65039;"}
    obs = "".join(f"<li>{icon.get(o.get('kind'), '')} {e(o['text'])} <span class='ai-meta'>({e(o.get('source', ''))})</span></li>"
                  for o in rep.get("observations", [])) or "<li>No observations.</li>"
    st_color = {"failing": "#dc2626", "passing": "#16a34a", "untested": "#94a3b8"}
    story_rows = "".join(
        f"<tr><td>{e(s['id'])}</td><td><b>{e(s['title'])}</b><br><span class='ai-meta'>As a {e(s['as_a'])}, I want {e(s['i_want'])}"
        f"{', so that ' + e(s['so_that']) if s.get('so_that') else ''}.</span>"
        f"<ul>{''.join('<li>' + e(c) + '</li>' for c in s['acceptance_criteria'])}</ul></td>"
        f"<td>{e(s['priority'])}</td>"
        f"<td style='color:{st_color.get(s['status'], '#94a3b8')};font-weight:600'>{e(s['status'])}</td>"
        f"<td>{e(', '.join(s['linked_bugs']))}</td></tr>"
        for s in rep.get("user_stories", []))
    return (f"<section><h2>Bug Detection</h2><div class='summary'>{cards}</div>"
            f"<table><tr><th>ID</th><th>Severity</th><th>Finding</th><th>Fields</th><th>Suggested fix</th><th>By</th></tr>{bug_rows}</table></section>"
            f"<section><h2>Observations</h2><ul>{obs}</ul></section>"
            f"<section><h2>User Stories <span class='ai-meta'>(written by: {e(str(rep.get('stories_source', '')))})</span></h2>"
            f"<table><tr><th>ID</th><th>Story &amp; acceptance criteria</th><th>Priority</th><th>Status</th><th>Bugs</th></tr>{story_rows}</table></section>")


def history_block():
    """HTML for the Test Run History section from results/history.jsonl (ai_wrapper/history.py). All text escaped."""
    path = os.path.join(RESULTS_DIR, "history.jsonl")
    rows = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    if not rows:
        return ("<section><h2>Test Run History</h2><p>No runs recorded yet. Run <code>py ai_wrapper/history.py</code> "
                "(run_all.py does this automatically).</p></section>")
    e = html.escape
    body = ""
    for r in reversed(rows[-20:]):
        rate = r.get("pass_rate")
        color = "#16a34a" if rate == 100 else ("#d97706" if rate is not None and rate >= 70 else "#dc2626")
        bar = (f"<div style='background:#0f172a;border-radius:6px;width:110px;height:10px;display:inline-block'>"
               f"<div style='background:{color};width:{rate or 0}%;height:10px;border-radius:6px'></div></div> "
               f"<b style='color:{color}'>{rate if rate is not None else '-'}%</b>")
        titles = r.get("bug_titles", {})
        new = "".join(f"<li style='color:#f87171'>+ {e(titles.get(k, k))}</li>" for k in r.get("new_bugs", []))
        gone = "".join(f"<li style='color:#4ade80'>&minus; {e(k.split('|')[0])} (resolved)</li>" for k in r.get("resolved_bugs", []))
        failed = ", ".join(r.get("failed_tests", [])[:6]) + (" ..." if len(r.get("failed_tests", [])) > 6 else "")
        body += (f"<tr><td>#{int(r.get('run_no', 0))}</td><td>{e(str(r.get('recorded_at', '')))}</td>"
                 f"<td>{int(r.get('passed', 0))}/{int(r.get('total', 0))}<br>{bar}</td>"
                 f"<td>{sum((r.get('bug_counts') or {}).values())}</td>"
                 f"<td><ul style='margin:0;padding-left:1rem'>{new}{gone}</ul></td>"
                 f"<td class='ai-meta'>{e(failed) or '&mdash;'}</td></tr>")
    return ("<section><h2>Test Run History <span class='ai-meta'>(latest 20 of " + str(len(rows)) + ")</span></h2>"
            "<table><tr><th>Run</th><th>When</th><th>Passed</th><th>Bugs</th><th>Changes vs previous</th><th>Failed tests</th></tr>"
            + body + "</table></section>")


def details_block():
    """HTML 'Test Details': every test of the latest pytest run with its input, expected result and actual output.
    Reads results/quality.db (io column written by quality_suite/io_capture.py). All text is HTML-escaped."""
    import sqlite3
    e = html.escape
    db = os.path.join(RESULTS_DIR, "quality.db")
    head = "<section id='test-details'><h2>Test Details <span class='ai-meta'>(input &rarr; expected &rarr; actual output)</span></h2>"
    if not os.path.exists(db):
        return head + "<p>No test results yet. Run <code>py run_all.py</code>.</p></section>"
    try:
        with sqlite3.connect(db) as conn:
            conn.row_factory = sqlite3.Row
            # One pipeline run writes several pytest sessions (generated + quality suite): take all runs
            # that started within 30 minutes of the newest one.
            ids = [r[0] for r in conn.execute(
                "SELECT id FROM runs WHERE started_at >= datetime((SELECT MAX(started_at) FROM runs), '-30 minutes')")]
            rows = conn.execute(
                "SELECT * FROM test_results WHERE run_id IN (%s) ORDER BY run_id, id" % ",".join("?" * len(ids)),
                ids).fetchall() if ids else []
    except sqlite3.Error:
        return head + "<p>The results database could not be read.</p></section>"
    if not rows:
        return head + "<p>No tests recorded yet.</p></section>"
    color = {"passed": "#16a34a", "failed": "#dc2626", "skipped": "#94a3b8"}
    items = ""
    for r in rows[:300]:
        try:
            calls = json.loads(r["io"]) if "io" in r.keys() and r["io"] else []
        except ValueError:
            calls = []
        if calls:
            io = "".join(
                f"<div class='io-call'><b>{e(str(c.get('method', '')))} {e(str(c.get('url', '')))}</b>"
                f"<div class='ai-meta'>Input</div><pre>{e(json.dumps(c.get('input') or {}, indent=1, ensure_ascii=False))}</pre>"
                f"<div class='ai-meta'>Output &mdash; "
                + (f"HTTP {e(str(c.get('status')))}, {e(str(c.get('ms')))} ms" if 'status' in c else f"no response ({e(str(c.get('error', '')))})")
                + f"</div><pre>{e(str(c.get('output', '')))}</pre></div>" for c in calls)
        else:
            io = ("<p class='ai-meta'>No HTTP call recorded (browser test). Network trace:</p>"
                  f"<pre>{e(r['http_trace'] or 'none')}</pre>")
        err = f"<div class='ai-meta'>Error</div><pre>{e(r['error'])}</pre>" if r["error"] else ""
        diag = f"<div class='ai-meta'>Diagnosis ({e(r['diagnosis_provider'] or '')})</div><pre>{e(r['diagnosis'])}</pre>" if r["diagnosis"] else ""
        items += (f"<details class='test'><summary><span style='color:{color.get(r['outcome'], '#94a3b8')};font-weight:700'>"
                  f"{e(r['outcome'].upper())}</span> {e(r['name'])} <span class='ai-meta'>&middot; {e(r['layer'] or '')} "
                  f"&middot; {r['duration_s']}s</span></summary>"
                  f"<div class='ai-meta'>Intent</div><p>{e(r['intent'] or '')}</p>"
                  f"<div class='ai-meta'>Target field(s)</div><p>{e(r['target_fields'] or '-')}</p>"
                  f"<div class='ai-meta'>Expected</div><p>{e(r['expected'] or '')}</p>{io}{err}{diag}</details>")
    more = f"<p class='ai-meta'>Showing 300 of {len(rows)} tests.</p>" if len(rows) > 300 else ""
    return head + f"<p class='ai-meta'>{len(rows)} test(s) from the latest pipeline run.</p>{items}{more}</section>"


def build():
    case_model = safe_load_json("feature_model_caseA.json") or safe_load_json("feature_model_caseB.json")
    pw_results = safe_load_json("playwright_results.json") or []
    pytest_results = safe_load_json("pytest_results.json") or {}
    locust_row = load_locust_stats()

    pw_passed = sum(1 for r in pw_results if r["passed"])
    pw_total = len(pw_results)

    pt_passed = pytest_results.get("passed", 0)
    pt_total = pytest_results.get("total", 0)

    ai_block = ai_analysis_block()
    insights = insights_block()
    history = history_block()
    details = details_block()
    case_label = case_model["case"] if case_model else "N/A"
    backend_meta = safe_load_json("backend_rules.json")
    if case_label == "A" and backend_meta:
        source_label = f"Backend reference: <code>{backend_meta.get('reference_path')}</code>"
    else:
        source_label = "Black-box inference (fuzzing) — no backend reference supplied"

    field_rows = ""
    if case_model:
        for f in case_model["fields"]:
            conf = f.get("confidence", 1.0)
            conf_pct = f"{conf*100:.0f}%"
            color = "#16a34a" if conf >= 0.8 else ("#d97706" if conf >= 0.5 else "#dc2626")
            field_rows += f"""
            <tr>
              <td>{f['name']}</td><td>{f['type']}</td><td>{f['required']}</td>
              <td>{f['source']}</td>
              <td><span style="color:{color};font-weight:600">{conf_pct}</span></td>
            </tr>"""

    pw_rows = "".join(
        f"<tr><td>{r['test']}</td><td style='color:{"#16a34a" if r["passed"] else "#dc2626"}'>"
        f"{'PASS' if r['passed'] else 'FAIL'}</td><td>{r.get('detail','')}</td></tr>"
        for r in pw_results
    )

    locust_block = "<p>No Locust run data found. Run <code>locust -f tests_generated/locustfile.py --headless -u 20 -r 5 -t 30s --csv=results/locust</code> first.</p>"
    if locust_row:
        locust_block = f"""
        <div class="metrics">
          <div class="metric"><span>{locust_row.get('Request Count','-')}</span><label>Total Requests</label></div>
          <div class="metric"><span>{locust_row.get('Failure Count','-')}</span><label>Failures</label></div>
          <div class="metric"><span>{locust_row.get('Median Response Time','-')} ms</span><label>Median Latency</label></div>
          <div class="metric"><span>{locust_row.get('Average Response Time','-')} ms</span><label>Avg Latency</label></div>
          <div class="metric"><span>{locust_row.get('Requests/s','-')}</span><label>Requests/sec</label></div>
        </div>"""

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>AI Web-Form Testing Framework — Dashboard</title>
<style>
  body {{ font-family: 'Segoe UI', Arial, sans-serif; background:#0f172a; color:#e2e8f0; margin:0; padding:2rem; }}
  h1 {{ color:#38bdf8; }}
  .badge {{ display:inline-block; padding:.25rem .75rem; border-radius:999px; background:#1e293b; color:#94a3b8; font-size:.8rem; margin-left:.5rem; }}
  section {{ background:#1e293b; border-radius:14px; padding:1.5rem; margin-top:1.5rem; box-shadow:0 10px 30px rgba(0,0,0,.3); }}
  h2 {{ margin-top:0; color:#f1f5f9; border-bottom:1px solid #334155; padding-bottom:.5rem; }}
  table {{ width:100%; border-collapse:collapse; margin-top:1rem; }}
  th, td {{ text-align:left; padding:.5rem .75rem; border-bottom:1px solid #334155; font-size:.9rem; }}
  th {{ color:#94a3b8; text-transform:uppercase; font-size:.75rem; letter-spacing:.05em; }}
  .summary {{ display:flex; gap:1.5rem; flex-wrap:wrap; }}
  .card {{ background:#0f172a; border-radius:10px; padding:1rem 1.5rem; flex:1; min-width:160px; text-align:center; }}
  .card span {{ display:block; font-size:2rem; font-weight:700; color:#38bdf8; }}
  .card label {{ font-size:.8rem; color:#94a3b8; }}
  .metrics {{ display:flex; gap:1.5rem; flex-wrap:wrap; margin-top:1rem; }}
  .metric {{ background:#0f172a; border-radius:10px; padding:1rem 1.5rem; flex:1; min-width:140px; text-align:center; }}
  .metric span {{ display:block; font-size:1.5rem; font-weight:700; color:#f59e0b; }}
  .metric label {{ font-size:.75rem; color:#94a3b8; }}
  h3 {{ color:#cbd5e1; margin-bottom:.3rem; }}
  li {{ margin:.3rem 0; line-height:1.4; }}
  .ai-meta {{ font-size:.8rem; color:#94a3b8; font-weight:400; }}
  nav.top {{ display:flex; gap:1rem; flex-wrap:wrap; margin-bottom:1rem; }}
  nav.top a {{ color:#38bdf8; text-decoration:none; background:#1e293b; padding:.4rem .9rem; border-radius:8px; font-size:.85rem; }}
  details.test {{ background:#0f172a; border-radius:8px; padding:.6rem 1rem; margin:.5rem 0; }}
  details.test summary {{ cursor:pointer; }}
  details.test pre {{ background:#020617; padding:.5rem; border-radius:6px; white-space:pre-wrap; overflow-wrap:anywhere; max-height:240px; overflow:auto; font-size:.8rem; margin:.2rem 0 .6rem; }}
  .io-call {{ border-left:3px solid #334155; padding-left:.8rem; margin:.5rem 0; }}
  .sev {{ display:inline-block; padding:.1rem .6rem; border-radius:999px; color:#0f172a; font-weight:700; font-size:.75rem; text-transform:uppercase; }}
</style>
</head>
<body>
  <nav class="top">
    <a id="wt-home" href="http://127.0.0.1:5050/">&larr; Web Tester</a>
    <a id="wt-hist" href="http://127.0.0.1:5050/dashboard">Web Tester run history</a>
    <a href="#test-details">Test details</a>
  </nav>
  <script>if (location.protocol.indexOf('http') === 0) {{ document.getElementById('wt-home').href = '/'; document.getElementById('wt-hist').href = '/dashboard'; }}</script>
  <h1>AI-Based Web-Form Testing Framework <span class="badge">Case {case_label}: {source_label}</span></h1>

  <section>
    <h2>Overview</h2>
    <div class="summary">
      <div class="card"><span>{pw_passed}/{pw_total}</span><label>Playwright (Functional)</label></div>
      <div class="card"><span>{pt_passed}/{pt_total}</span><label>PyTest (Contract/Unit)</label></div>
      <div class="card"><span>{len(case_model['fields']) if case_model else 0}</span><label>Fields Analyzed</label></div>
    </div>
  </section>

  {ai_block}

  {insights}

  {history}

  {details}

  <section>
    <h2>Extracted / Inferred Field Model</h2>
    <table>
      <tr><th>Field</th><th>Type</th><th>Required</th><th>Source</th><th>Confidence</th></tr>
      {field_rows}
    </table>
  </section>

  <section>
    <h2>Functional Test Results (Playwright)</h2>
    <table>
      <tr><th>Test</th><th>Result</th><th>Detail</th></tr>
      {pw_rows}
    </table>
  </section>

  <section>
    <h2>Performance Metrics (Locust)</h2>
    {locust_block}
  </section>
</body>
</html>
"""
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Dashboard built -> {OUT_PATH}")


if __name__ == "__main__":
    build()
