"""
AI-assisted test-case generation.

    feature model (fields + rules from SRS / backend reference / black-box inference)
      -> an LLM (OpenRouter free model, see llm_client.py) proposes edge cases as JSON
      -> every case is validated, de-duplicated and cross-checked against a deterministic rule oracle
      -> results/ai_cases_case<A|B>.json    the reviewable suite; reused until the form's rules change
      -> tests_generated/test_ai_cases.py   data-driven pytest file picked up by run_all.py

Safety nets, so an unreliable (free) model can never make the suite flaky or empty:
  * Rule oracle: where the documented rules decide a value (below min, too long, blank required field,
    malformed email, non-numeric number...) the RULES set the expectation and the AI's opinion is
    recorded but overridden. Only cases the rules cannot decide keep the AI's expectation, and those
    are labelled "(AI-suggested)" in the dashboard.
  * Every case also asserts the universal property "the server never answers 5xx".
  * Without a reachable model, a deterministic rule-based set is generated instead (source: rule_based).
  * The suite is cached against a hash of the field rules, so repeated runs are identical and do not
    spend free-tier quota. Use refresh=True / --refresh to ask the model again.
"""
import hashlib
import json
import math
import os
import re
import time

from ai_wrapper.llm_client import ask_json, active_provider

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RESULTS_DIR = os.path.join(ROOT, "results")
TESTS_DIR = os.path.join(ROOT, "tests_generated")
TEST_FILE = os.path.join(TESTS_DIR, "test_ai_cases.py")

SKIP_TYPES = {"file", "checkbox", "radio", "hidden", "submit", "button", "image", "reset"}
CATEGORIES = ("boundary", "format", "required", "type", "length", "whitespace",
              "unicode", "injection", "equivalence", "other")
MAX_VALUE_LEN = 300
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def cases_path(case: str) -> str:
    return os.path.join(RESULTS_DIR, f"ai_cases_case{case}.json")


def _fmt(n) -> str:
    return str(int(n)) if float(n) == int(n) else str(n)


# --------------------------------------------------------------------------- rule oracle
def oracle(field: dict, value: str):
    """True = the documented rules require acceptance, False = they require rejection,
    None = the rules do not decide (so the expectation must not be asserted as fact)."""
    required = bool(field.get("required"))
    ftype = (field.get("type") or "text").lower()
    if value == "":
        return False if required else None
    n = len(value)
    if field.get("min_len") and n < field["min_len"]:
        return False
    if field.get("max_len") and n > field["max_len"]:
        return False
    if field.get("pattern"):
        try:
            if not re.fullmatch(field["pattern"], value):
                return False
        except re.error:
            pass
    if ftype == "email" and not EMAIL_RE.match(value):
        return False
    bounded = field.get("min") is not None or field.get("max") is not None
    if ftype == "number" or bounded:
        try:
            num = float(value)
        except ValueError:
            return False
        if math.isnan(num) or math.isinf(num):
            return None
        if field.get("min") is not None and num < field["min"]:
            return False
        if field.get("max") is not None and num > field["max"]:
            return False
        if bounded and re.fullmatch(r"-?\d+", value):
            return True
    return None


def usable_fields(model: dict) -> list:
    return [f for f in model.get("fields", []) if f.get("name") and (f.get("type") or "text").lower() not in SKIP_TYPES]


# --------------------------------------------------------------------------- deterministic cases
def rule_based_cases(model: dict) -> list:
    """Model-independent edge cases; expectations come only from the oracle ("any" when undecided)."""
    raw = []
    for f in usable_fields(model):
        name, ftype = f["name"], (f.get("type") or "text").lower()
        probes = [
            ("whitespace", "Whitespace-only value", "   "),
            ("injection", "SQL-injection style text", "' OR '1'='1' --"),
            ("injection", "HTML/script tag in value", "<script>alert(1)</script>"),
            ("unicode", "Unicode, accents and emoji", "Zo\u00eb \u00d8rsted \u65e5\u672c\u8a9e \U0001F642"),
            ("format", "The literal text 'null'", "null"),
            ("length", "Very long value (300 characters)", "a" * 300),
        ]
        if ftype == "email":
            probes += [("format", "Email without a dot in the domain", "user@localhost"),
                       ("format", "Email containing a space", "jane doe@example.com")]
        if ftype == "number" or f.get("min") is not None or f.get("max") is not None:
            probes += [("type", "Not a number", "abc"), ("type", "Negative number", "-1"), ("type", "Zero", "0")]
            if f.get("min") is not None:
                probes += [("boundary", f"Exactly the minimum ({_fmt(f['min'])})", _fmt(f["min"])),
                           ("boundary", f"One below the minimum ({_fmt(f['min'] - 1)})", _fmt(f["min"] - 1))]
            if f.get("max") is not None:
                probes += [("boundary", f"Exactly the maximum ({_fmt(f['max'])})", _fmt(f["max"])),
                           ("boundary", f"One above the maximum ({_fmt(f['max'] + 1)})", _fmt(f["max"] + 1))]
        if f.get("min_len"):
            probes.append(("boundary", f"Exactly the minimum length ({f['min_len']})", "a" * f["min_len"]))
        if f.get("max_len"):
            probes += [("boundary", f"Exactly the maximum length ({f['max_len']})", "a" * f["max_len"]),
                       ("boundary", f"One over the maximum length ({f['max_len'] + 1})", "a" * (f["max_len"] + 1))]
        for category, title, value in probes:
            verdict = oracle(f, value)
            raw.append({"field": name, "title": title, "category": category, "value": value,
                        "expect": "any" if verdict is None else ("accept" if verdict else "reject"),
                        "expect_source": "rules", "rationale": "Derived from the documented field rules."
                        if verdict is not None else "Robustness probe: the server must not crash.",
                        "origin": "rules", "ai_expected": None, "corrected_by_rules": False})
    return raw


# --------------------------------------------------------------------------- LLM cases
SYSTEM = ("You are a senior QA engineer designing edge-case tests for a web form. "
          "Reply with ONE JSON object and nothing else.")

REPLY_SHAPE = ('{"cases":[{"field":"<field name>","title":"<short title>","category":'
               '"<boundary|format|required|type|length|whitespace|unicode|injection|equivalence>",'
               '"value":"<the value, max 120 chars, as a JSON string>","expect":"accept|reject|any",'
               '"rationale":"<one sentence>"}]}')


def _field_brief(f: dict) -> dict:
    keys = ("name", "label", "type", "required", "min", "max", "min_len", "max_len", "pattern")
    brief = {k: f.get(k) for k in keys if f.get(k) not in (None, "")}
    if f.get("notes"):
        brief["notes"] = [str(n)[:120] for n in f["notes"][:3]]
    return brief


def build_prompt(model: dict, per_field: int, total: int) -> str:
    fields = [_field_brief(f) for f in usable_fields(model)]
    black_box = model.get("case") == "B"
    return (
        f"Form under test (method {model.get('method', 'POST')}, endpoint {model.get('submit_endpoint', '/submit')}).\n"
        f"Fields and documented rules:\n{json.dumps(fields, indent=1, ensure_ascii=False)}\n\n"
        f"Design up to {per_field} high-value test cases PER FIELD (at most {total} in total). Each case sets exactly "
        "ONE field to a test value while every other field keeps a valid value, then submits the form.\n"
        "Cover: values just inside and just outside every documented limit; wrong type or format; empty and "
        "whitespace-only values; unusual-but-legal values (accents, apostrophes, plus-addressing, unicode); and hostile "
        "input (SQL-injection style strings, HTML/script tags) which a robust form must handle without crashing. "
        "Mix cases that must be ACCEPTED with cases that must be REJECTED.\n"
        "Use only the documented rules. If a rule is not documented, do not guess: set expect to \"any\" "
        "(the only requirement is then that the server must not crash).\n"
        + ("The rules were inferred by probing a live form (black box), so use \"any\" for anything not shown above.\n"
           if black_box else "")
        + "\nReply with exactly this JSON shape:\n" + REPLY_SHAPE
    )


def _validate_ai(raw, model: dict, limit: int) -> list:
    items = raw.get("cases") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    by_name = {f["name"]: f for f in usable_fields(model)}
    out = []
    for it in items:
        if not isinstance(it, dict) or it.get("field") not in by_name:
            continue
        field = by_name[it["field"]]
        value = it.get("value")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            value = _fmt(value)
        if not isinstance(value, str) or "\x00" in value:
            continue
        value = value[:MAX_VALUE_LEN]
        ai_expect = str(it.get("expect", "any")).strip().lower()
        if ai_expect not in ("accept", "reject", "any"):
            ai_expect = "any"
        category = str(it.get("category", "other")).strip().lower()
        verdict = oracle(field, value)
        if verdict is None:
            expect, source = ai_expect, "ai"
        else:
            expect, source = ("accept" if verdict else "reject"), "rules"
        out.append({
            "field": field["name"],
            "title": (str(it.get("title") or "AI edge case").strip() or "AI edge case")[:90],
            "category": category if category in CATEGORIES else "other",
            "value": value, "expect": expect, "expect_source": source,
            "rationale": str(it.get("rationale") or "")[:200], "origin": "ai",
            "ai_expected": ai_expect,
            "corrected_by_rules": source == "rules" and ai_expect in ("accept", "reject") and ai_expect != expect,
        })
        if len(out) >= limit:
            break
    return out


def model_hash(model: dict, per_field: int, total: int) -> str:
    blob = json.dumps({"fields": [_field_brief(f) for f in usable_fields(model)], "method": model.get("method"),
                       "endpoint": model.get("submit_endpoint"), "per_field": per_field, "total": total},
                      sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _merge(ai_cases: list, rule_cases: list, total: int) -> list:
    """AI cases win on (field, value) clashes; rule-based cases fill in what the model missed."""
    seen, merged = set(), []
    for c in ai_cases + rule_cases:
        key = (c["field"], c["value"])
        if key in seen:
            continue
        seen.add(key)
        merged.append(c)
    merged = merged[:total]
    counters = {"ai": 0, "rules": 0}
    for c in merged:
        counters[c["origin"]] += 1
        c["id"] = f"{'AI' if c['origin'] == 'ai' else 'RB'}-{counters[c['origin']]:03d}"
    return merged


# --------------------------------------------------------------------------- public API
def load_model(case: str) -> dict:
    path = os.path.join(RESULTS_DIR, f"feature_model_case{case}.json")
    if not os.path.exists(path):
        raise FileNotFoundError(f"Feature model not found: {path} (run build_feature_model.py first)")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def generate_cases(case: str = "A", refresh: bool = False) -> dict:
    """Build (or reuse) the AI-assisted suite for the given case and save it to results/. Never raises on AI failure."""
    model = load_model(case)
    per_field = int(os.environ.get("AI_CASES_PER_FIELD", "6"))
    total = int(os.environ.get("AI_CASES_MAX", "80"))
    digest = model_hash(model, per_field, total)

    path = cases_path(case)
    if not refresh and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("model_hash") == digest and cached.get("cases"):
                print(f"AI cases: field rules unchanged -> reusing {len(cached['cases'])} cases "
                      f"({cached.get('source')}, {cached.get('llm')}). Use --refresh to regenerate.")
                cached["reused"] = True
                return cached
        except (OSError, ValueError):
            pass

    rule_cases = rule_based_cases(model)
    ai_cases, label, err = [], "none", None
    if active_provider() != "none":
        raw, label = ask_json(build_prompt(model, per_field, total), SYSTEM, max_tokens=4500)
        ai_cases = _validate_ai(raw, model, total)
        if not ai_cases:
            err = "the model returned no usable cases"
    else:
        err = "no LLM provider configured (set OPENROUTER_API_KEY in .env)"

    cases = _merge(ai_cases, rule_cases, total)
    n_ai = sum(1 for c in cases if c["origin"] == "ai")
    doc = {
        "case": case,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "llm+rules" if n_ai else "rule_based",
        "llm": label if n_ai else "none",
        "llm_error": err,
        "model_hash": digest,
        "form": {"endpoint": model.get("submit_endpoint"), "method": model.get("method", "POST")},
        "stats": {
            "total": len(cases), "from_ai": n_ai, "from_rules": len(cases) - n_ai,
            "ai_expectation_only": sum(1 for c in cases if c["expect_source"] == "ai" and c["expect"] != "any"),
            "corrected_by_rules": sum(1 for c in cases if c.get("corrected_by_rules")),
            "ai_proposed": len(ai_cases),
        },
        "cases": cases,
    }
    os.makedirs(RESULTS_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2, ensure_ascii=False)
    if err:
        print(f"AI cases: {err}; using the deterministic rule-based set only.")
    print(f"AI cases: {len(cases)} cases ({n_ai} AI, {len(cases) - n_ai} rule-based; "
          f"{doc['stats']['corrected_by_rules']} AI expectations corrected by rules) -> {path}")
    return doc


TEST_TEMPLATE = '''"""AUTO-GENERATED by generator/gen_ai_cases.py (ai_wrapper/case_generator.py) -- do not edit by hand.
AI-assisted edge cases for Case __CASE__: __N__ cases read from results/ai_cases_case__CASE__.json
(suite source: __SOURCE__; LLM: __LLM__). The suite is regenerated only when the form's field rules
change; ask the model for a fresh set with:  py generator/gen_ai_cases.py __CASE__ --refresh

Every case sets ONE field of the valid baseline payload to a probing value and asserts:
  * the server never answers 5xx, whatever the input;
  * expect=reject -> a 4xx validation response;  expect=accept -> a success response.
Cases whose accept/reject expectation came only from the AI (the documented rules do not decide them) are
labelled "(AI-suggested)". Set AI_CASES_STRICT=0 to report those as xfail instead of failures.
"""
import json
import os

import pytest

from test_contract import VALID_PAYLOAD, URL, session

METHOD = "__METHOD__"
STRICT = os.environ.get("AI_CASES_STRICT", "1") != "0"
_CASES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "results", "ai_cases_case__CASE__.json")
with open(_CASES_PATH, encoding="utf-8") as _f:
    CASES = json.load(_f)["cases"]

_EXPECTED = {
    "accept": "Accepted with a success status",
    "reject": "Rejected with a 4xx validation error",
    "any": "No server error (5xx)",
}


def _param(c):
    suffix = " (AI-suggested)" if c["expect_source"] == "ai" and c["expect"] != "any" else ""
    mark = pytest.mark.description(
        intent="[AI] " + c["title"] + suffix,
        fields=[c["field"]],
        expected=_EXPECTED[c["expect"]],
    )
    return pytest.param(c, id=c["id"], marks=mark)


@pytest.mark.parametrize("case", [_param(c) for c in CASES])
def test_ai_generated_case(case):
    """AI-generated edge case: one field set to a probing value, every other field valid."""
    payload = dict(VALID_PAYLOAD)
    payload[case["field"]] = case["value"]
    if METHOD == "GET":
        r = session.get(URL, params=payload, timeout=10, allow_redirects=True)
    else:
        r = session.post(URL, data=payload, timeout=10, allow_redirects=True)
    where = f"{case['field']}={case['value']!r}"
    assert r.status_code < 500, f"Server error {r.status_code} for {where} ({case['title']})"
    if case["expect"] == "any":
        return
    succeeded = r.status_code in (200, 201, 204, 302, 303) or r.ok
    problem = None
    if case["expect"] == "reject" and not (400 <= r.status_code < 500):
        problem = f"expected a 4xx rejection for {where}, got {r.status_code}. Why: {case['rationale']}"
    elif case["expect"] == "accept" and not succeeded:
        problem = f"expected acceptance for {where}, got {r.status_code}. Why: {case['rationale']}"
    if problem:
        if case["expect_source"] == "ai" and not STRICT:
            pytest.xfail("AI-suggested expectation not confirmed: " + problem)
        pytest.fail(problem, pytrace=False)
'''


def write_tests(doc: dict) -> str | None:
    """Write tests_generated/test_ai_cases.py for the suite (removes a stale one when there are no cases)."""
    if not doc.get("cases"):
        if os.path.exists(TEST_FILE):
            os.remove(TEST_FILE)
        return None
    text = (TEST_TEMPLATE.replace("__CASE__", doc["case"]).replace("__N__", str(len(doc["cases"])))
            .replace("__SOURCE__", doc.get("source", "?")).replace("__LLM__", str(doc.get("llm", "none")))
            .replace("__METHOD__", str(doc["form"].get("method", "POST")).upper()))
    os.makedirs(TESTS_DIR, exist_ok=True)
    with open(TEST_FILE, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"AI cases: generated {len(doc['cases'])} pytest cases -> {TEST_FILE}")
    return TEST_FILE
