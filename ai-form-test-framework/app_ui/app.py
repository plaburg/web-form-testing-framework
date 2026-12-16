"""Web UI for the form tester. Start:  python app_ui/app.py  then open http://127.0.0.1:5050/

The page loads no past results; a run is shown only when you start it or pick it in History."""
import json
import os
import re
import sys
import tempfile
import threading
from pathlib import Path

from flask import Flask, Response, abort, jsonify, render_template, request, send_from_directory

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from webtester import report  # noqa: E402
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
    if request.method == "POST" and not request.headers.get("X-WebTester"):
        abort(403)


@app.get("/")
def index():
    srs = sorted(p.name for p in (ROOT / "srs").glob("*") if p.suffix in (".md", ".txt"))
    return render_template("index.html", srs=srs)


def worker(session, temp):
    try:
        rep = session.run()
        try:  # plain-English explanation saved beside report.json; never affects the results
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
            session = Session(url, srs, form.getlist("levels"), form.get("users", 10), form.get("seconds", 10),
                              form.get("p95_ms", 1000), form.get("load_ms", 3000),
                              progress=lambda m: state["log"].append(m))
        except ValueError:
            return jsonify(error="Load settings must be numbers."), 400
        state.update(running=True, id=session.id, log=[], error=None)
    threading.Thread(target=worker, args=(session, temp), daemon=True).start()
    return jsonify(id=session.id)


@app.get("/api/status")
def status():
    since = request.args.get("since", 0, type=int)
    return jsonify(running=state["running"], id=state["id"], error=state["error"], log=state["log"][since:])


def load(run_id):
    path = RUNS / run_id / "report.json"
    if not re.fullmatch(r"[\w-]+", run_id) or not path.is_file():
        abort(404)
    return json.loads(path.read_text(encoding="utf-8"))


@app.get("/api/runs")
def runs():
    ids = sorted((p.parent.name for p in RUNS.glob("*/report.json")), reverse=True)[:25]
    return jsonify([{k: r[k] for k in ("id", "url", "mode", "started", "summary")} for r in map(load, ids)])


@app.get("/api/runs/<run_id>")
def run_report(run_id):
    return jsonify(load(run_id))


@app.get("/api/runs/<run_id>/summary")
def run_summary(run_id):
    return Response(plain_summary(load(run_id)), mimetype="text/plain")


@app.get("/runs/<run_id>/<name>")
def artifact(run_id, name):
    rep = load(run_id)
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
