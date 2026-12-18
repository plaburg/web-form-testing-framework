"""Show what the tool sees on a page (like Stagehand's observe / Midscene's locate / CodeceptJS's pause): every field
and button, the plain-English name to use for it in a scenario, the rules the tool will test it against, and where
those rules came from. Read-only: nothing is submitted.   python -m webtester URL --observe"""
from .scenario import BTN, BTN_JS, _label


def _rules(rules):
    keep = {k: v for k, v in rules.items() if k not in ("type", "required") and v not in (None, "", False)}
    return ", ".join(f"{k}={v}" for k, v in keep.items())


def describe(s):
    """Plain-text description of the form on s.page (s must have run discover())."""
    page = s.page
    form = f"form #{s.form} on the page" if s.form >= 0 else "no <form> element (controls found on the page itself)"
    lines = [f"Page:   {s.url}", f"Title:  {page.title() or '(none)'}", f"Form:   {form}",
             "", "Fields (use these names in scenarios):"]
    for f in s.fields:
        rules = s.rules[f["name"]]
        extra = _rules(rules)
        lines.append(f'  "{_label(f)}"   {f["type"]}{", required" if rules.get("required") else ""}'
                     f'{"  [" + extra + "]" if extra else ""}   (name={f["name"]}, rules from {s.source[f["name"]]})')
        if f["options"]:
            lines.append("      options: " + ", ".join(repr(o) for o in f["options"][:10]))
    scope = page.locator("form").nth(s.form) if s.form >= 0 else page
    buttons = [d["text"] for d in scope.locator(BTN).evaluate_all(BTN_JS) if d["visible"] and d["text"]]
    lines += ["", "Buttons and links:"] + [f'  "{b}"' for b in dict.fromkeys(buttons)]
    first = s.fields[0] if s.fields else None
    lines += ["", "Try in a scenario:", "  Scenario: My first check", "    open the form"]
    if first:
        lines.append(f'    fill "{_label(first)}" with {{valid}}')
    if buttons:
        lines.append(f'    click "{buttons[0]}"')
    lines += ["    expect the response is accepted", "",
              "Generate a full starter file with:  python -m webtester URL --gen-scenarios FILE"]
    return "\n".join(lines)
