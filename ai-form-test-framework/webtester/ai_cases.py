"""AI-generated edge cases (level "ai_cases", opt-in; needs an AI provider, by default OpenRouter free models).

The AI only proposes INPUT VALUES. It never decides what the right answer is:
  * a value that clearly breaks a known rule (SRS or declared HTML) is expected to be rejected,
  * an ordinary value that satisfies every known rule is expected to be accepted,
  * every other value (unicode, emoji, odd whitespace, ...) has no rule-based verdict, so the only thing
    checked is that the server handles it safely: no HTTP 5xx, no leaked stack trace, no reflected markup.
The AI's own opinion of the expected result is ignored, so a wrong AI answer cannot produce a false pass or fail.
Cases are replayed against the server like the api level (browser bypassed). Proposals are cached in
results/ai_cache.json so reruns are repeatable and free."""
import re

from . import ai
from .cases import _ok, field_cases

MAX_PER_FIELD, MAX_TOTAL, MAX_LEN = 4, 24, 300
SKIP_TYPES = ("checkbox", "radio", "file", "date")
SYSTEM = "You are a senior QA engineer helping a web-form test tool. Answer ONLY with one JSON object, no prose."


def testable(field, rule):
    return field["tag"] != "select" and (rule.get("type") or field["type"]) not in SKIP_TYPES


def oracle(field, rule, value):
    """'reject' / 'accept' when the known rules give a verdict for value, else None (no verdict)."""
    kind = rule.get("type") or field["type"]
    if value == "":
        return "reject" if rule.get("required") else "accept"
    if kind == "number":
        try:
            num = float(value)
        except ValueError:
            return "reject"
        if not re.fullmatch(r"-?\d+", value):
            return None
        lo, hi = rule.get("min"), rule.get("max")
        return "reject" if (lo is not None and num < lo) or (hi is not None and num > hi) else "accept"
    if len(value) < rule.get("min_len", 0) or len(value) > rule.get("max_len", 10**9):
        return "reject"
    if "min_digits" in rule and sum(c.isdigit() for c in value) < rule["min_digits"]:
        return "reject"
    if not _ok(value, rule):
        return "reject"
    if rule.get("no_digits") and any(c.isdigit() for c in value):
        return "reject"
    if rule.get("no_special") and re.search(r"[^\w\s]|_", value):
        return "reject"
    is_mail = kind == "email" or "email" in field["name"].lower()
    if is_mail and not re.fullmatch(r"[^@\s]+@[^@\s]+", value):
        return "reject"
    plain = value.isascii() and value.isprintable() and value == value.strip()
    if plain and (not is_mail or re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value)):
        return "accept"
    return None


def _brief(field, rule):
    keep = {k: v for k, v in rule.items() if k != "type" and v not in (None, "", False)}
    rules = ", ".join(k if v is True else f"{k}={v}" for k, v in keep.items()) or "none declared"
    return f'- name={field["name"]} type={rule.get("type") or field["type"]} label="{field.get("label") or ""}" rules: {rules}'


def build_prompt(fields, rules):
    return (
        "A web form has these fields:\n" + "\n".join(_brief(f, rules[f["name"]]) for f in fields) + "\n\n"
        f"Propose up to {MAX_PER_FIELD} unusual but realistic INPUT VALUES per field that developers often handle badly "
        "and that are NOT plain boundary values: whitespace-only or padded values, accented/unicode/RTL text, emoji, "
        "apostrophes and hyphens in names, uppercase or plus-addressed emails, decimals or scientific notation for "
        "numbers, repeated separators, very long but plausible text. Each value is a plain string of at most 120 "
        "characters. Reply with JSON exactly like:\n"
        '{"cases":[{"field":"<name>","value":"<string>","why":"<at most 8 words>"}]}'
    )


def normalise(raw, fields, rules):
    """Turn the AI's raw list into [{field, value, expect, why}] using only the rules as oracle."""
    names = {f["name"]: f for f in fields}
    known = {n: {c[2] for c in field_cases(f, rules[n]) if isinstance(c[2], str)} for n, f in names.items()}
    seen, per, out = set(), {}, []
    for c in raw if isinstance(raw, list) else []:
        if not isinstance(c, dict) or c.get("field") not in names or not isinstance(c.get("value"), str):
            continue
        name = c["field"]
        value = "".join(ch for ch in c["value"] if ch.isprintable())[:MAX_LEN]
        if (name, value) in seen or value in known[name] or per.get(name, 0) >= MAX_PER_FIELD:
            continue
        seen.add((name, value))
        per[name] = per.get(name, 0) + 1
        expect = oracle(names[name], rules[name], value) or "safe handling"
        out.append(dict(field=name, value=value, expect=expect, why=str(c.get("why") or "edge case")[:60]))
        if len(out) >= MAX_TOTAL:
            break
    return out


def propose(s):
    """(cases, label). label names the model that answered, 'cache' for a cached answer, or the failure."""
    fields = [f for f in s.fields if testable(f, s.rules[f["name"]])]
    if not fields:
        return [], "no testable fields"
    prompt, labels = build_prompt(fields, s.rules), []

    def compute():
        obj, label = ai.ask_json(prompt, SYSTEM, 2000)
        labels.append(label)
        raw = obj.get("cases") if obj else None
        return raw if isinstance(raw, list) and raw else None

    raw = ai._cached("ai_cases", prompt, compute)
    return normalise(raw, fields, s.rules), (labels[0] if labels else "cache")


def run(s):
    """Implementation of Session.ai_cases."""
    ai.use_cache = getattr(s, "use_cache", True)
    provider = ai.provider()
    if provider == "none":
        s.add("ai_cases", "AI edge cases could not be generated", "inconclusive", technique="AI edge case",
              expected="AI-proposed inputs", actual="no AI provider available (set OPENROUTER_API_KEY in .env)")
        return
    cases, label = propose(s)
    if not cases:
        s.add("ai_cases", "AI edge cases could not be generated", "inconclusive", technique="AI edge case",
              expected="AI-proposed inputs", actual=f"the AI gave no usable cases ({label})"[:200])
        return
    s.warnings.append(f"AI edge cases: {len(cases)} input value(s) proposed by {label}. Expected results come from the "
                      "requirements/HTML rules, never from the AI; values without a rule-based verdict only check safe handling.")
    for c in cases:
        short = c["value"] if len(c["value"]) <= 24 else c["value"][:21] + "..."
        technique = "AI robustness" if c["expect"] == "safe handling" else "AI edge case"
        severity = "critical" if c["expect"] == "safe handling" else "major"
        s.api_case("ai_cases", f'{c["why"]}: {short!r}', c["field"], c["value"], c["expect"], technique, severity)
