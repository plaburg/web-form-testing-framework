"""Run history: list, trend, what changed between runs, and archiving a run as one zip."""
import json
import zipfile
from pathlib import Path


def load_runs(runs_dir, url=None, limit=None):
    """Saved reports, oldest first. Unreadable runs are skipped. Optional URL substring filter."""
    out = []
    for p in sorted(Path(runs_dir).glob("*/report.json")):
        try:
            rep = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not url or url.lower() in rep.get("url", "").lower():
            out.append(rep)
    return out[-limit:] if limit else out


def key(r):
    return f'{r["level"]}|{r["field"]}|{r["title"]}'


def bugs(rep):
    return [r for r in rep["results"] if r["status"] in ("failed", "error")]


def pass_rate(rep):
    s = rep["summary"]
    return round(100 * s["passed"] / s["total"], 1) if s["total"] else 0.0


def trend(reports):
    return [dict(id=r["id"], started=r["started"], url=r["url"], total=r["summary"]["total"],
                 passed=r["summary"]["passed"], failed=r["summary"]["failed"], error=r["summary"]["error"],
                 pass_rate=pass_rate(r)) for r in reports]


def previous(runs_dir, rep):
    """The latest earlier run of the same URL, or None."""
    earlier = [r for r in load_runs(runs_dir, rep["url"]) if r["id"] < rep["id"] and r["url"] == rep["url"]]
    return earlier[-1] if earlier else None


def diff(prev, cur):
    """Bugs new in cur, fixed since prev, and still open (by level|field|title)."""
    if prev is None:
        return dict(new=[], fixed=[], still=[], baseline=True)
    p, c = {key(r): r for r in bugs(prev)}, {key(r): r for r in bugs(cur)}
    return dict(new=[c[k] for k in c if k not in p], fixed=[p[k] for k in p if k not in c],
                still=[c[k] for k in c if k in p], baseline=False)


def table(runs_dir, url=None):
    rows = ["Started             Run id                    Total  Pass%  Failed  Error  URL"]
    for r in reversed(load_runs(runs_dir, url)):
        s = r["summary"]
        rows.append(f'{r["started"]}  {r["id"]:25} {s["total"]:5}  {pass_rate(r):5}  {s["failed"]:6}  {s["error"]:5}  {r["url"]}')
    return "\n".join(rows) if len(rows) > 1 else "No saved runs."


def archive(run_dir, dest_dir):
    """Zip one run (report, dashboard, log, inputs/outputs, summary, screenshots, load CSVs) for storage."""
    run_dir, dest_dir = Path(run_dir), Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{run_dir.name}.zip"
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(run_dir.rglob("*")):
            if f.is_file():
                z.write(f, f"{run_dir.name}/{f.relative_to(run_dir).as_posix()}")
    return dest
