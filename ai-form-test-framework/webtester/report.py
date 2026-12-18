"""CI and sharing formats for a report dict."""
from html import escape
from xml.sax.saxutils import quoteattr


def junit(rep):
    s = rep["summary"]
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           f'<testsuite name="webtester" tests="{s["total"]}" failures="{s["failed"]}" errors="{s["error"]}" '
           f'skipped="{s["inconclusive"]}" time="{rep["duration_s"]}">']
    tags = {"failed": "failure", "error": "error", "inconclusive": "skipped"}
    for r in rep["results"]:
        name = f'{r["id"]} {r["field"]} {r["title"]}'
        head = f'  <testcase classname={quoteattr(r["level"])} name={quoteattr(clean(name))} time="{r["ms"] / 1000}"'
        if r["status"] in tags:
            msg = clean(f'expected {r["expected"]}; got {r["actual"]}')
            out.append(f'{head}><{tags[r["status"]]} message={quoteattr(msg)}/></testcase>')
        else:
            out.append(head + "/>")
    return "\n".join(out + ["</testsuite>"])


def clean(text):
    return "".join(c for c in text if c in "\t\n" or ord(c) >= 32)


def _block(v):
    if v in (None, "", {}):
        return "  (none recorded)"
    if isinstance(v, dict):
        return "\n".join(f"  {k}: {clean(str(x))}" for k, x in v.items())
    return "  " + clean(str(v))


def inspect(rep, test_id=None, status=None):
    """Plain-text view of what each test entered (inputs) and what came back (outputs).
    Filter by test id (e.g. 'TC007') and/or status ('failed')."""
    rows = [r for r in rep["results"]
            if (not test_id or r["id"] == test_id.upper()) and (not status or r["status"] == status)]
    if not rows:
        return "No matching tests."
    out = []
    for r in rows:
        out += [f'{r["id"]} [{r["status"].upper()}] {r["level"]} | {r["field"] or "-"} | {r["title"]}',
                f'  technique: {r["technique"] or "-"}   expected: {r["expected"] or "-"}   actual: {r["actual"] or "-"}',
                "  INPUTS ENTERED:", _block(r.get("inputs")),
                "  OUTPUTS RECEIVED:", _block(r.get("outputs")), ""]
    return "\n".join(out)


def html(rep):
    cols = ("id", "level", "field", "title", "technique", "expected", "actual", "status", "severity")
    detail = lambda r: "<td><details><summary>view</summary><b>Inputs</b><pre>%s</pre><b>Outputs</b><pre>%s</pre></details></td>" % (
        escape(_block(r.get("inputs"))), escape(_block(r.get("outputs"))))
    rows = "".join("<tr class='%s'>%s%s</tr>" % (r["status"], "".join(f"<td>{escape(str(r[c]))}</td>" for c in cols), detail(r))
                   for r in rep["results"])
    notes = "".join(f"<li>{escape(w)}</li>" for w in rep["warnings"])
    return f"""<!doctype html><meta charset="utf-8"><title>Test report {escape(rep['id'])}</title>
<style>body{{font:14px system-ui,sans-serif;margin:24px}}table{{border-collapse:collapse;width:100%}}
td,th{{border:1px solid #ccc;padding:4px 8px;text-align:left;vertical-align:top;word-break:break-word}}
.failed,.error{{background:#fde8e8}}.inconclusive{{background:#fff4d6}}</style>
<h1>Web form test report</h1><p>{escape(rep['url'])} &middot; {escape(rep['mode'])} &middot; {escape(rep['started'])}</p>
<p>{' &middot; '.join(f'{k}: {v}' for k, v in rep['summary'].items())}</p><ul>{notes}</ul>
<table><tr>{''.join(f'<th>{c}</th>' for c in cols)}<th>inputs / outputs</th></tr>{rows}</table>"""
