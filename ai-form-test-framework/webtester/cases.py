"""Test design: equivalence partitioning and boundary value analysis.
A case exists only when a requirement (SRS) or a declared HTML constraint gives its expected result."""
import re

from .data import candidates


def html_rules(field):
    """Black-box oracle: the constraints the page itself declares."""
    r = {"required": field["required"], "type": field["type"]}
    for attr, key in (("min", "min"), ("max", "max"), ("minlength", "min_len"), ("maxlength", "max_len")):
        v = field.get(attr)
        if v not in (None, "") and re.fullmatch(r"-?\d+", str(v)):
            r[key] = int(v)
    if field.get("pattern"):
        r["pattern"] = f"^(?:{field['pattern']})$"
    return r


def text_of(n, rule, kind):
    if kind == "email":
        local = max(1, n - len("@example.com"))
        return "a" * local + "@example.com"
    if kind == "password":
        return ("Aa1x" * (n // 4 + 1))[:n]
    return "a" * n


def _ok(value, rule):
    p = rule.get("pattern")
    try:
        return not p or re.search(p, value) is not None
    except re.error:
        return False


def valid_value(field, rule, fake=None):
    """A value satisfying every known rule, or None if one cannot be built."""
    kind = rule.get("type") or field["type"]
    if field["tag"] == "select":
        return next((o for o in field["options"] if o), None)
    if kind in ("checkbox", "radio"):
        return True
    if kind == "number":
        lo, hi = rule.get("min"), rule.get("max")
        n = lo if lo is not None else (hi if hi is not None else 25)
        if lo is not None and hi is not None:
            n = (lo + hi) // 2
        return str(n)
    if kind == "date":
        return "2000-01-15"
    name = field["name"].lower()
    size = max(rule.get("min_len", 0), min(rule.get("max_len", 12), 12))
    options = list(candidates(field, rule, fake)) if fake else []
    if kind == "email" or "email" in name:
        options.append("qa.tester@example.com")
    if kind == "tel" or "phone" in name or "min_digits" in rule:
        options.append("9" * max(rule.get("min_digits", 10), 1))
    if kind == "password":
        options.append(text_of(max(size, 12) if rule.get("max_len", 99) >= 12 else size, rule, kind))
    if "url" == kind:
        options.append("https://example.com")
    options += ["Jane Doe", text_of(size, rule, kind), "1" * size, "A" * size, "4111111111111111"]
    for v in options:
        if rule.get("min_len", 0) <= len(v) <= rule.get("max_len", 10**6) and _ok(v, rule):
            return v
    return None


def field_cases(field, rule):
    """Yield (technique, title, value, expect) with expect in accept/reject."""
    kind = rule.get("type") or field["type"]
    if field["tag"] == "select" or kind in ("checkbox", "radio", "file"):
        if rule.get("required") and kind != "radio":
            yield "Required", "blank value", False if kind == "checkbox" else "", "reject"
        return
    if rule.get("required"):
        yield "Required", "blank value", "", "reject"
    else:
        yield "Equivalence", "optional field left blank", "", "accept"

    def boundary(label, value, expect):
        if expect == "accept" and not _ok(value, rule):
            return []
        return [("Boundary", label, value, expect)]

    if kind == "number":
        lo, hi = rule.get("min"), rule.get("max")
        if lo is not None:
            yield from boundary(f"min-1 ({lo - 1})", str(lo - 1), "reject")
            yield from boundary(f"min ({lo})", str(lo), "accept")
        if hi is not None:
            yield from boundary(f"max ({hi})", str(hi), "accept")
            yield from boundary(f"max+1 ({hi + 1})", str(hi + 1), "reject")
        yield "Equivalence", "non-numeric text", "abc", "reject"
        return
    for unit, make in (("len", lambda n: text_of(n, rule, kind)), ("digits", lambda n: "9" * n)):
        lo, hi = rule.get("min_" + unit), rule.get("max_" + unit)
        word = "characters" if unit == "len" else "digits"
        if lo is not None and lo > 1:
            yield from boundary(f"{lo - 1} {word} (min-1)", make(lo - 1), "reject")
            yield from boundary(f"{lo} {word} (min)", make(lo), "accept")
        if hi is not None and hi <= 5000:
            yield from boundary(f"{hi} {word} (max)", make(hi), "accept")
            yield from boundary(f"{hi + 1} {word} (max+1)", make(hi + 1), "reject")
    if kind == "email":
        yield "Equivalence", "address without @", "qa.example.com", "reject"
        yield "Equivalence", "address without domain", "qa@", "reject"
    if "min_digits" in rule:
        yield "Equivalence", "letters instead of digits", "abcdefghijk", "reject"
    elif rule.get("pattern") and not _ok("!! ??", rule):
        yield "Equivalence", "value violating the pattern", "!! ??", "reject"
    if rule.get("no_digits"):
        yield "Equivalence", "digits in a letters-only field", "Jane2 Doe", "reject"
    if rule.get("no_special"):
        yield "Equivalence", "special characters", "Jane@#Doe", "reject"
