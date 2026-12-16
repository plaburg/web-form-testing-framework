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


def html(rep):
    cols = ("id", "level", "field", "title", "technique", "expected", "actual", "status", "severity")
    rows = "".join("<tr class='%s'>%s</tr>" % (r["status"], "".join(f"<td>{escape(str(r[c]))}</td>" for c in cols))
                   for r in rep["results"])
    notes = "".join(f"<li>{escape(w)}</li>" for w in rep["warnings"])
    return f"""<!doctype html><meta charset="utf-8"><title>Test report {escape(rep['id'])}</title>
<style>body{{font:14px system-ui,sans-serif;margin:24px}}table{{border-collapse:collapse;width:100%}}
td,th{{border:1px solid #ccc;padding:4px 8px;text-align:left;vertical-align:top;word-break:break-word}}
.failed,.error{{background:#fde8e8}}.inconclusive{{background:#fff4d6}}</style>
<h1>Web form test report</h1><p>{escape(rep['url'])} &middot; {escape(rep['mode'])} &middot; {escape(rep['started'])}</p>
<p>{' &middot; '.join(f'{k}: {v}' for k, v in rep['summary'].items())}</p><ul>{notes}</ul>
<table><tr>{''.join(f'<th>{c}</th>' for c in cols)}</tr>{rows}</table>"""
