"""Web UI for the form tester. Start:  python app_ui/app.py  then open http://127.0.0.1:5050/

The page loads no past results; a run is shown only when you start it or pick it in History."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from flask import Flask, Response, abort, jsonify, render_template, request, send_from_directory

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from webtester import dashboard, history, insights, report  # noqa: E402
from webtester.summary import plain_summary  # noqa: E402
from webtester.engine import RUNS, Session, is_local  # noqa: E402

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
state = {"running": False, "id": None, "log": [], "error": None}
lock = threading.Lock()


@app.before_request
def local_only():
    """Block other sites from driving this local server (DNS rebinding and CSRF)."""
    if request.host.split(":")[0] not in ("127.0.0.1", "localhost"):
        abort(403)
    if request.method in ("POST", "DELETE", "PUT", "PATCH") and not request.headers.get("X-WebTester"):
        abort(403)


@app.get("/")
def index():
    srs = sorted(p.name for p in (ROOT / "srs").glob("*") if p.suffix in (".md", ".txt"))
    return render_template("index.html", srs=srs)


def worker(session, temp):
    try:
        rep = session.run()
        try:
            (session.dir / "summary.txt").write_text(plain_summary(rep), encoding="utf-8")
        except Exception:
            pass
    except Exception as e:
        state["error"] = str(e).split("\n")[0][:300]
    finally:
        state["running"] = False
        if temp:
            os.unlink(temp)


@app.post("/api/run")
def start():
    form, temp, srs = request.form, None, None
    url = form.get("url", "").strip()
    if not re.match(r"https?://[^/\s]+", url):
        return jsonify(error="Enter a full URL starting with http:// or https://"), 400
    if not is_local(url) and form.get("authorized") != "true":
        return jsonify(error="Confirm that you are allowed to send test data to this site."), 400
    with lock:
        if state["running"]:
            return jsonify(error="A run is already in progress."), 409
        upload = request.files.get("upload")
        if upload and upload.filename:
            suffix = Path(upload.filename).suffix.lower()
            if suffix not in (".md", ".txt", ".json", ".py"):
                return jsonify(error="Requirements must be .md, .txt, .json or .py"), 400
            fd, temp = tempfile.mkstemp(suffix=suffix)
            os.close(fd)
            upload.save(temp)
            srs = temp
        elif form.get("srs"):
            srs = str(ROOT / "srs" / Path(form["srs"]).name)
        try:
            text = form.get("scenarios", "").strip()
            session = Session(url, srs, form.getlist("levels"), form.get("users", 10), form.get("seconds", 10),
                              form.get("p95_ms", 1000), form.get("load_ms", 3000),
                              progress=lambda m: state["log"].append(m),
                              scenarios=(text + "\n") if text else None, use_ai=form.get("ai") == "true")
        except ValueError:
            return jsonify(error="Load settings must be numbers."), 400
        state.update(running=True, id=session.id, log=[], error=None)
    threading.Thread(target=worker, args=(session, temp), daemon=True).start()
    return jsonify(id=session.id)


@app.get("/api/status")
def status():
    since = request.args.get("since", 0, type=int)
    return jsonify(running=state["running"], id=state["id"], error=state["error"], log=state["log"][since:])


def _try_load(run_id):
    """Like load(), but returns None instead of aborting the whole request -- used when
    listing many runs, where one unreadable folder should not break the rest."""
    path = RUNS / run_id / "report.json"
    if not re.fullmatch(r"[\w-]+", run_id) or not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def load(run_id):
    rep = _try_load(run_id)
    if rep is None:
        abort(404)
    return rep


@app.get("/api/runs")
def runs():
    """History: every saved run, newest first, optionally filtered by a URL substring."""
    q = request.args.get("q", "").strip().lower()
    limit = max(1, min(request.args.get("limit", 200, type=int) or 200, 1000))
    out = []
    for run_id in sorted((p.parent.name for p in RUNS.glob("*/report.json")), reverse=True):
        rep = _try_load(run_id)
        if rep is None or (q and q not in rep.get("url", "").lower()):
            continue
        out.append({k: rep[k] for k in ("id", "url", "mode", "started", "summary")})
        if len(out) >= limit:
            break
    return jsonify(out)


@app.delete("/api/runs/<run_id>")
def delete_run(run_id):
    """Remove one saved run (its report, screenshots and log) from history permanently."""
    if not re.fullmatch(r"[\w-]+", run_id):
        abort(404)
    path = RUNS / run_id
    if not path.is_dir():
        abort(404)
    with lock:
        if state["running"] and state["id"] == run_id:
            return jsonify(error="That run is still in progress."), 409
    shutil.rmtree(path, ignore_errors=True)
    return "", 204


@app.get("/api/runs/<run_id>")
def run_report(run_id):
    return jsonify(load(run_id))


@app.get("/api/runs/<run_id>/tests")
def run_tests(run_id):
    """Inputs entered and outputs received for every test; ?status=failed or ?id=TC007 to filter, ?format=text."""
    rep = load(run_id)
    tid, st = request.args.get("id"), request.args.get("status")
    if request.args.get("format") == "text":
        return Response(report.inspect(rep, tid, st), mimetype="text/plain")
    rows = [{k: r.get(k) for k in ("id", "level", "field", "title", "status", "expected", "actual", "inputs", "outputs")}
            for r in rep["results"] if (not tid or r["id"] == tid.upper()) and (not st or r["status"] == st)]
    return jsonify(rows)


@app.post("/api/runs/<run_id>/insights")
def run_insights(run_id):
    """(Re)run the AI bug analysis of a saved run; the bug dashboard then shows it."""
    load(run_id)
    if state["running"]:
        return jsonify(error="A run is in progress."), 409
    insights.refresh(run_id, RUNS, True)
    return jsonify(ok=True)


@app.get("/dashboard")
def dashboard_index():
    """Every saved run with a pass-rate trend, linking to each run's bug dashboard."""
    return Response(dashboard.build_index(RUNS, "/runs/{id}/dashboard.html"), mimetype="text/html")


@app.get("/framework-dashboard")
def framework_dashboard():
    """The run_all.py dashboard (bugs, observations, user stories, run history, per-test input/output),
    rebuilt from the latest results on every visit so it is never stale."""
    folder = ROOT / "dashboard"
    try:
        subprocess.run([sys.executable, str(folder / "build_dashboard.py")], cwd=folder, timeout=60,
                       capture_output=True)
    except Exception:
        pass  # fall back to the last built page
    page = folder / "dashboard.html"
    if not page.is_file():
        abort(404)
    return Response(page.read_text(encoding="utf-8"), mimetype="text/html")


@app.get("/api/runs/<run_id>/archive.zip")
def run_archive(run_id):
    load(run_id)
    dest = history.archive(RUNS / run_id, RUNS.parent / "archive")
    return send_from_directory(dest.parent, dest.name, as_attachment=True)


@app.get("/api/runs/<run_id>/summary")
def run_summary(run_id):
    return Response(plain_summary(load(run_id)), mimetype="text/plain")


@app.get("/runs/<run_id>/<name>")
def artifact(run_id, name):
    rep = load(run_id)
    if name == "dashboard.html":   # built on demand, so older runs get one too
        return Response(dashboard.build(rep, RUNS / run_id, RUNS), mimetype="text/html")
    if name in ("junit.xml", "report.html"):
        body, kind = (report.junit(rep), "application/xml") if name == "junit.xml" else (report.html(rep), "text/html")
        return Response(body, mimetype=kind, headers={"Content-Disposition": f"attachment; filename={run_id}-{name}"})
    return send_from_directory(RUNS / run_id, name)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5050))
    if "--no-browser" not in sys.argv:
        import webbrowser
        threading.Timer(1, webbrowser.open, [f"http://127.0.0.1:{port}/"]).start()
    app.run(host="127.0.0.1", port=port, threaded=True)
