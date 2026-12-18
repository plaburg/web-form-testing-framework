"""Self-contained visual bug dashboard (one HTML file, no server, no internet needed).

build(rep, run_dir, runs_dir)  -> HTML for one run: headline numbers, bugs by severity with the exact
                                   inputs/outputs and screenshots, level and field heat map, trend and
                                   new/fixed bugs versus the previous run, logs and how to reproduce.
build_index(runs_dir, link)    -> HTML listing every saved run with a pass-rate trend."""
import base64
from html import escape as e
from pathlib import Path

from . import history
from .report import _block

COLORS = {"passed": "#2e7d32", "failed": "#c62828", "inconclusive": "#b26a00", "error": "#6a1b9a"}
SEV = ("critical", "major", "minor", "error")
LEVELS = ("unit", "functional", "api", "security", "accessibility", "elements", "performance", "ai_cases", "scenario")

CSS = """
:root{--bg:#f6f7f9;--card:#fff;--ink:#1d2433;--mut:#5f6b7a;--line:#dde2e8}
@media(prefers-color-scheme:dark){:root{--bg:#12161c;--card:#1b212a;--ink:#e6e9ee;--mut:#9aa6b4;--line:#2c3541}}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 system-ui,sans-serif;background:var(--bg);color:var(--ink)}
main{max-width:1100px;margin:0 auto;padding:20px}h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:0 0 10px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin:14px 0}
.muted{color:var(--mut)}.tiles{display:flex;gap:10px;flex-wrap:wrap}
.tile{flex:1;min-width:120px;border:1px solid var(--line);border-radius:8px;padding:10px 12px}
.tile b{display:block;font-size:24px}.tile.failed b{color:#c62828}.tile.passed b{color:#2e7d32}
.tile.inconclusive b{color:#b26a00}.tile.error b{color:#6a1b9a}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid var(--line);padding:5px 8px;text-align:left;vertical-align:middle}
.heat td{text-align:center;min-width:70px}.bug{border-left:5px solid #999;border-radius:6px;background:var(--card);
border:1px solid var(--line);border-left-width:5px;padding:10px 14px;margin:10px 0}
.sev-critical{border-left-color:#c62828}.sev-major{border-left-color:#ef6c00}.sev-minor{border-left-color:#f9a825}
.sev-error{border-left-color:#6a1b9a}.bug h3{font-size:14px;margin:0 0 4px}
.badge{display:inline-block;padding:1px 7px;border-radius:10px;font-size:11px;color:#fff;background:#546e7a;margin-right:4px}
.b-new{background:#c62828}.b-critical{background:#c62828}.b-major{background:#ef6c00}.b-minor{background:#9e7a00}.b-error{background:#6a1b9a}
.io{display:grid;grid-template-columns:1fr 1fr;gap:10px}@media(max-width:700px){.io{grid-template-columns:1fr}}
pre{background:rgba(127,127,127,.12);padding:8px;border-radius:6px;overflow:auto;white-space:pre-wrap;word-break:break-word;margin:4px 0;font-size:12px}
button{border:1px solid var(--line);background:var(--card);color:var(--ink);border-radius:16px;padding:3px 12px;cursor:pointer}
button.on{background:#1565c0;color:#fff;border-color:#1565c0}input[type=search]{padding:4px 10px;border:1px solid var(--line);border-radius:16px;background:var(--card);color:var(--ink)}
img.shot{max-width:420px;width:100%;border:1px solid var(--line);border-radius:6px;display:block;margin-top:6px}
code{background:rgba(127,127,127,.15);padding:1px 5px;border-radius:4px}
.b-ai{background:#1565c0}.obsl{list-style:none;margin:8px 0;padding:0}.obs{padding:6px 0;border-bottom:1px solid var(--line)}
.ai-note{margin:6px 0;padding:6px 10px;border-left:3px solid #1565c0;background:rgba(21,101,192,.08);border-radius:4px}
"""

JS = """
const bugs=[...document.querySelectorAll('.bug')];let sev='';
function f(){const q=document.getElementById('q').value.toLowerCase();
bugs.forEach(b=>b.hidden=(sev&&b.dataset.sev!==sev)||(q&&!b.dataset.t.includes(q)));
document.querySelectorAll('[data-f]').forEach(x=>x.classList.toggle('on',x.dataset.f===sev))}
document.querySelectorAll('[data-f]').forEach(x=>x.onclick=()=>{sev=x.dataset.f;f()});
document.getElementById('q').oninput=f;
"""


def _stack(counts, w=320):
    total = sum(counts.values()) or 1
    x, parts = 0.0, []
    for k, color in COLORS.items():
        n = counts.get(k, 0)
        if n:
            wd = w * n / total
            parts.append(f'<rect x="{x:.1f}" width="{wd:.1f}" height="14" fill="{color}"><title>{k}: {n}</title></rect>')
            x += wd
    return f'<svg width="{w}" height="14" role="img" aria-label="{e(str(counts))}">{"".join(parts)}</svg>'


def _trend(tr):
    if len(tr) < 2:
        return '<p class="muted">The trend appears once this URL has been tested two or more times.</p>'
    W, H, P = 600, 150, 26
    step = (W - 2 * P) / (len(tr) - 1)
    y = lambda v: H - P - v / 100 * (H - 2 * P)
    pts = [(P + i * step, y(t["pass_rate"])) for i, t in enumerate(tr)]
    grid = "".join(f'<line x1="{P}" x2="{W - P}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke="#8884" />'
                   f'<text x="2" y="{y(v) + 3:.1f}" font-size="10" fill="#889">{v}%</text>' for v in (0, 50, 100))
    dots = "".join(f'<circle cx="{x:.1f}" cy="{yy:.1f}" r="4" fill="#1565c0"><title>{e(t["started"])}: '
                   f'{t["pass_rate"]}% passed, {t["failed"]} failed, {t["error"]} error</title></circle>'
                   for (x, yy), t in zip(pts, tr))
    line = " ".join(f"{x:.1f},{yy:.1f}" for x, yy in pts)
    return (f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="Pass rate over time">{grid}'
            f'<polyline points="{line}" fill="none" stroke="#1565c0" stroke-width="2"/>{dots}</svg>')


def _shot(run_dir, name):
    try:
        p = Path(run_dir) / name
        if name and p.is_file() and p.stat().st_size < 600_000:
            return f'<img class="shot" alt="Screenshot when this failed" src="data:image/png;base64,{base64.b64encode(p.read_bytes()).decode()}">'
    except Exception:
        pass
    return ""


def _sev(r):
    return "error" if r["status"] == "error" else (r.get("severity") or "major")


def _card(r, run_dir, is_new, notes=None):
    sev = _sev(r)
    n = (notes or {}).get(r["id"])
    note = (f'<div class="ai-note"><span class="badge b-ai">AI</span> <b>Likely cause:</b> {e(n.get("cause", ""))} '
            f'<b>Suggested fix:</b> {e(n.get("fix", ""))}</div>') if n else ""
    text = " ".join(str(r.get(k) or "") for k in ("id", "level", "field", "title", "actual", "expected")).lower()
    new = '<span class="badge b-new">NEW</span>' if is_new else ""
    return (f'<article class="bug sev-{sev}" data-sev="{sev}" data-t="{e(text)}">'
            f'<h3><span class="badge b-{sev}">{sev}</span>{new}'
            f'<span class="badge">{e(r["id"])}</span>{e(r["title"])} '
            f'<small class="muted">{e(r["level"])} · {e(r["field"] or "page")}</small></h3>'
            f'<div><b>Expected:</b> {e(str(r["expected"]))} &nbsp; <b>Actual:</b> {e(str(r["actual"]))}</div>'
            f'<div class="muted">Technique: {e(r["technique"] or "-")} · Requirement source: {e(r.get("requirement") or "-")}</div>'
            f'{note}<details><summary>Inputs entered / outputs received</summary><div class="io">'
            f'<div><b>Inputs</b><pre>{e(_block(r.get("inputs")))}</pre></div>'
            f'<div><b>Outputs</b><pre>{e(_block(r.get("outputs")))}</pre></div></div></details>'
            f'{_shot(run_dir, r.get("screenshot"))}</article>')


_ST_COLOR = {"passed": "#137333", "failed": "#c5221f", "error": "#c5221f", "inconclusive": "#8a5a00"}


def _log_entry(r):
    st = str(r.get("status") or "")
    return (f'<details class="logtest" data-st="{e(st)}" style="border-top:1px solid #8884;padding:4px 0">'
            f'<summary><b style="color:{_ST_COLOR.get(st, "inherit")}">{e(st.upper())}</b> '
            f'<code>{e(str(r.get("id") or ""))}</code> {e(str(r.get("title") or ""))} '
            f'<small class="muted">{e(str(r.get("level") or ""))} &middot; {e(str(r.get("field") or "page"))}</small></summary>'
            f'<div><b>Expected:</b> {e(str(r.get("expected")))} &nbsp; <b>Actual:</b> {e(str(r.get("actual")))}</div>'
            f'<div class="io"><div><b>Inputs</b><pre>{e(_block(r.get("inputs")))}</pre></div>'
            f'<div><b>Outputs</b><pre>{e(_block(r.get("outputs")))}</pre></div></div></details>')


def _test_log(results, raw_log):
    """Test log: every test in run order, each expandable to the inputs entered and outputs received,
    plus the raw run log underneath. All text is HTML-escaped."""
    entries = "".join(_log_entry(r) for r in results) or '<p class="muted">No tests were recorded.</p>'
    counts = {}
    for r in results:
        counts[r.get("status")] = counts.get(r.get("status"), 0) + 1
    options = '<option value="">All tests (%d)</option>' % len(results) + "".join(
        '<option value="%s">%s (%d)</option>' % (e(str(s)), e(str(s)), n) for s, n in counts.items())
    script = ("<script>(function(){var s=document.getElementById('logfilter'),b=document.getElementById('logall');"
              "function rows(){return document.querySelectorAll('details.logtest');}"
              "s.onchange=function(){rows().forEach(function(d){d.style.display=(!s.value||d.dataset.st===s.value)?'':'none';});};"
              "b.onclick=function(){var open=b.dataset.o!=='1';rows().forEach(function(d){if(d.style.display!=='none')d.open=open;});"
              "b.dataset.o=open?'1':'0';b.textContent=open?'Collapse all':'Expand all';};})();</script>")
    return ('<div class="card" id="test-log"><h2>Test log</h2>'
            '<p class="muted">Click a test to read the inputs entered and the outputs received.</p>'
            '<p><select id="logfilter" aria-label="Filter tests by status">' + options + '</select> '
            '<button type="button" id="logall">Expand all</button></p>' + entries + script +
            f'<details><summary>Raw run log ({len(raw_log.splitlines())} lines)</summary><pre>{e(raw_log)}</pre></details></div>')


def _insights(rep):
    """Observations and bug detection card (rules always; AI when it ran)."""
    ins = rep.get("insights")
    if not ins:
        return ""
    ai = ins.get("ai") or {}
    status = (f'AI analysis by <code>{e(str(ai.get("model")))}</code>' if ai.get("used")
              else f'No AI analysis: {e(str(ai.get("error") or "not run"))}')
    summary = f'<p>{e(ins["summary"])}</p>' if ins.get("summary") else ""
    items = "".join(
        f'<li class="obs"><span class="badge b-{e(o["severity"])}">{e(o["severity"])}</span>'
        f'<span class="badge{" b-ai" if o["source"] == "ai" else ""}">{"AI" if o["source"] == "ai" else "rules"}</span>'
        f'<b>{e(o["title"])}</b> <span class="muted">{e(o["detail"])}</span>'
        + (f' <small class="muted">{e(", ".join(o["tests"]))}</small>' if o.get("tests") else "") + "</li>"
        for o in ins.get("observations", [])) or '<li class="muted">Nothing to report.</li>'
    return (f'<div class="card"><h2>Observations and bug detection</h2>{summary}<ul class="obsl">{items}</ul>'
            f'<p class="muted">{status} &middot; generated {e(ins.get("generated", ""))} &middot; refresh: '
            f'<code>python -m webtester --insights {e(rep["id"])}</code></p></div>')


def build(rep, run_dir, runs_dir=None):
    run_dir = Path(run_dir)
    runs_dir = Path(runs_dir) if runs_dir else run_dir.parent
    s, results = rep["summary"], rep["results"]
    prev = history.previous(runs_dir, rep)
    d = history.diff(prev, rep)
    new_keys = {history.key(r) for r in d["new"]}
    tr = history.trend(history.load_runs(runs_dir, rep["url"], 20))
    tiles = "".join(f'<div class="tile {k}"><b>{v}</b>{k}</div>' for k, v in
                    [("total", s["total"]), ("passed", s["passed"]), ("failed", s["failed"]),
                     ("inconclusive", s["inconclusive"]), ("error", s["error"])])
    tiles += f'<div class="tile"><b>{history.pass_rate(rep)}%</b>pass rate</div>'

    sev_counts = {k: sum(_sev(r) == k for r in history.bugs(rep)) for k in SEV}
    sev_rows = "".join(f'<tr><td><span class="badge b-{k}">{k}</span></td><td>{n}</td></tr>' for k, n in sev_counts.items())
    by_level = "".join(f'<tr><td>{lv}</td><td>{_stack({k: sum(r["level"] == lv and r["status"] == k for r in results) for k in COLORS})}</td>'
                       f'<td class="muted">{sum(r["level"] == lv for r in results)} tests</td></tr>'
                       for lv in LEVELS if any(r["level"] == lv for r in results))
    fields = sorted({r["field"] or "(page)" for r in results})
    lvls = [lv for lv in LEVELS if any(r["level"] == lv for r in results)]

    def cell(fld, lv):
        n = sum(1 for r in results if (r["field"] or "(page)") == fld and r["level"] == lv and r["status"] in ("failed", "error"))
        t = sum(1 for r in results if (r["field"] or "(page)") == fld and r["level"] == lv)
        if not t:
            return '<td class="muted">·</td>'
        a = min(0.15 + 0.25 * n, 0.85) if n else 0
        return f'<td style="background:rgba(198,40,40,{a})" title="{n} problem(s) of {t}">{n}/{t}</td>'
    heat = ("<table class='heat'><tr><th>Field</th>" + "".join(f"<th>{lv}</th>" for lv in lvls) + "</tr>"
            + "".join(f"<tr><td>{e(f)}</td>" + "".join(cell(f, lv) for lv in lvls) + "</tr>" for f in fields) + "</table>")

    ordered = sorted(history.bugs(rep), key=lambda r: (SEV.index(_sev(r)), r["id"]))
    cards = "".join(_card(r, run_dir, history.key(r) in new_keys, (rep.get("insights") or {}).get("bug_notes")) for r in ordered) or \
        '<p class="muted">No failed tests and no tool errors in this run.</p>'
    filters = "".join(f'<button data-f="{k}" type="button">{k if k else "all"} {sev_counts.get(k, len(ordered)) if k else len(ordered)}</button> '
                      for k in ("",) + SEV)

    if d["baseline"]:
        changes = '<p class="muted">First run of this URL: nothing earlier to compare with.</p>'
    else:
        li = lambda rows: "".join(f'<li>{e(r["level"])} · {e(r["field"] or "page")} · {e(r["title"])}</li>' for r in rows) or "<li class='muted'>none</li>"
        changes = (f'<p>Compared with <b>{e(prev["id"])}</b> ({e(prev["started"])}).</p><div class="io">'
                   f'<div><b>New problems ({len(d["new"])})</b><ul>{li(d["new"])}</ul></div>'
                   f'<div><b>Fixed since then ({len(d["fixed"])})</b><ul>{li(d["fixed"])}</ul></div></div>'
                   f'<p class="muted">{len(d["still"])} problem(s) still open.</p>')
    hist = "".join(f'<tr><td>{e(t["started"])}</td><td>{e(t["id"])}</td><td>{t["pass_rate"]}%</td><td>{t["failed"]}</td><td>{t["error"]}</td></tr>'
                   for t in reversed(tr))

    log_path = run_dir / "run.log"
    log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else "(no log was saved for this run)"
    lv = ",".join(rep.get("levels") or [])
    cmd = f'python -m webtester "{rep["url"]}"' + (f' --srs srs/{rep["srs"]}' if rep.get("srs") else "") \
        + (f" --levels {lv}" if lv else "") + f' --seed {rep.get("data_seed")}'
    warn = "".join(f"<li>{e(w)}</li>" for w in rep.get("warnings", [])) or "<li class='muted'>none</li>"
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Bug dashboard {e(rep['id'])}</title><style>{CSS}</style><main>
<p><a href="/">&larr; Web Tester</a> &middot; <a href="/dashboard">All runs</a> &middot; <a href="/framework-dashboard">Framework dashboard</a></p>
<h1>Bug dashboard</h1><div class="muted">{e(rep['url'])} · {e(rep['mode'])} · {e(rep['started'])} · {rep['duration_s']}s · run {e(rep['id'])}</div>
<div class="card"><div class="tiles">{tiles}</div></div>
{_insights(rep)}
<div class="card"><h2>Where the problems are</h2><div class="io"><div><b>By severity</b><table>{sev_rows}</table></div>
<div><b>By kind of check</b><table>{by_level}</table></div></div>
<p><b>Field × check heat map</b> <span class="muted">(problems / tests; darker is worse)</span></p>{heat}</div>
<div class="card"><h2>Bugs found ({len(ordered)})</h2><p>{filters}<input id="q" type="search" placeholder="Search bugs" aria-label="Search bugs"></p>{cards}</div>
<div class="card"><h2>Changes since the previous run</h2>{changes}</div>
<div class="card"><h2>History for this URL</h2>{_trend(tr)}<table><tr><th>Started</th><th>Run</th><th>Pass rate</th><th>Failed</th><th>Error</th></tr>{hist}</table></div>
<div class="card"><h2>Handover notes</h2><p><b>Re-run the same test:</b> <code>{e(cmd)}</code></p>
<p class="muted">The seed reproduces the generated test data. Inputs and outputs for every test: <code>python -m webtester --inspect {e(rep['id'])}</code>.
This page is a single file: archive or email it as is. A zip of the whole run: <code>python -m webtester --archive {e(rep['id'])}</code>.</p>
<b>Notes from the run</b><ul>{warn}</ul></div>
{_test_log(results, log)}
</main><script>{JS}</script></html>"""


def build_index(runs_dir, link="runs/{id}/dashboard.html"):
    reps = history.load_runs(runs_dir)
    rows = "".join(
        f'<tr><td>{e(r["started"])}</td><td>{e(r["url"])}</td><td>{e(r["mode"])}</td><td>{history.pass_rate(r)}%</td>'
        f'<td>{r["summary"]["failed"]}</td><td>{r["summary"]["error"]}</td>'
        f'<td><a href="{e(link.format(id=r["id"]))}">open dashboard</a></td></tr>' for r in reversed(reps)) \
        or '<tr><td colspan="7" class="muted">No saved runs yet.</td></tr>'
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Test history</title><style>{CSS}</style><main><p><a href="/">&larr; Web Tester</a> &middot; <a href="/framework-dashboard">Framework dashboard</a></p>
<h1>Test history</h1>
<div class="muted">{len(reps)} saved run(s). Newest first.</div>
<div class="card"><h2>Pass rate over the latest runs</h2>{_trend(history.trend(reps[-20:]))}</div>
<div class="card"><table><tr><th>Started</th><th>URL</th><th>Mode</th><th>Pass rate</th><th>Failed</th><th>Error</th><th></th></tr>{rows}</table></div></main></html>"""
