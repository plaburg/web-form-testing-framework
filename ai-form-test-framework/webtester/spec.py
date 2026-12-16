"""Requirements loader: SRS (.md/.txt), JSON Schema, or a VALIDATION_RULES .py file.
Python files are read with ast.literal_eval and are never executed."""
import ast
import json
import re
from pathlib import Path


def _key(s):
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


def _match(text, fields):
    """Field name for a table cell or a heading; a name in backticks or brackets wins."""
    for tok in re.findall(r"[`(]\s*([\w\-\[\]]+)\s*[`)]", text):
        for f in fields:
            if _key(tok) == _key(f):
                return f
    plain = _key(re.sub(r"^[#\s\d.]+", "", text))
    return next((f for f in fields if _key(f) == plain), None)


def _int(s):
    m = re.match(r"\s*(-?\d+)", s or "")
    return int(m.group(1)) if m else None


def _table_row(head, cells, rule):
    row = dict(zip(head, cells))
    kind = row.get("type", "").lower()
    for t in ("email", "password", "number", "integer", "tel", "text"):
        if t in kind:
            rule["type"] = {"integer": "number"}.get(t, t)
            break
    req = row.get("required", "").strip("* ").lower()
    if req:
        rule["required"] = req.startswith(("y", "true", "mandatory", "required"))
    numeric = rule.get("type") == "number"
    for h, v in row.items():
        n = _int(v)
        if n is None:
            continue
        if h.startswith(("min", "max")):
            end = h[:3]
            if "value" in h or (numeric and "len" not in h):
                rule[end] = n
            elif "digit" in v:
                rule[end + "_digits"] = n
            elif not numeric:
                rule[end + "_len"] = n
    pat = next((v for h, v in row.items() if "pattern" in h), "").strip("` ")
    if pat.startswith("^"):
        rule["pattern"] = pat.replace("\\|", "|")


def _prose(line, rule):
    low = line.lower()
    if re.search(r"\boptional\b(?!\s*['\"`]?\+)", low) and "status" in low:
        rule["required"] = False
    elif re.search(r"\b(mandatory|is required|are required)\b", low):
        rule["required"] = True
    if "data type" in low:
        for word, t in (("email", "email"), ("password", "password"), ("numeric integer", "number"),
                        ("integer", "number"), ("phone", "tel"), ("text", "text")):
            if word in low:
                rule["type"] = t
                break
    m = re.search(r"between\s+(-?\d+)\s+and\s+(-?\d+)(\s+characters|\s+digits)?", low)
    if m:
        unit = (m.group(3) or "").strip()
        suffix = {"characters": "_len", "digits": "_digits"}.get(unit, "" if rule.get("type") == "number" else None)
        if suffix is not None:
            rule["min" + suffix], rule["max" + suffix] = int(m.group(1)), int(m.group(2))
    for words, end in ((r"at least|minimum(?: of| length of)?", "min"), (r"at most|no more than|maximum(?: of| length of)?", "max")):
        m = re.search(rf"(?:{words})\s+(\d+)(\s+characters)?", low)
        if m and (m.group(2) or rule.get("type") == "number"):
            rule[end + ("_len" if m.group(2) else "")] = int(m.group(1))
    if re.search(r"numbers?\b[^.]*\b(disallowed|not allowed)", low):
        rule["no_digits"] = True
    if re.search(r"special characters\b[^.]*\b(disallowed|not allowed)", low):
        rule["no_special"] = True


def parse_text(text, fields):
    rules, head, current = {}, None, None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            current, head = _match(s, fields), None
        elif s.startswith("|"):
            cells = [c.strip().strip("`*") for c in re.split(r"(?<!\\)\|", s.strip("|"))]
            if head is None:
                head = [c.lower() for c in cells]
            elif not set(s) <= set("|-: "):
                f = next((m for m in (_match(c, fields) for c in cells[:1]) if m), None)
                if f:
                    _table_row(head, cells, rules.setdefault(f, {}))
        else:
            head = None
            if current and s:
                _prose(s, rules.setdefault(current, {}))
    return rules


def load_rules(path, fields):
    """Return {field: rule} for the given form field names."""
    p = Path(path)
    text = p.read_text(encoding="utf-8", errors="replace")
    if p.suffix.lower() in (".md", ".txt"):
        return parse_text(text, fields)
    if p.suffix.lower() == ".py":
        for node in ast.parse(text).body:
            if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "VALIDATION_RULES" for t in node.targets):
                raw = ast.literal_eval(node.value)
                break
        else:
            raise ValueError("No literal VALIDATION_RULES dict found")
    elif p.suffix.lower() == ".json":
        schema = json.loads(text)
        names = {"minLength": "min_len", "maxLength": "max_len", "minimum": "min", "maximum": "max", "pattern": "pattern"}
        raw = {}
        for n, s in schema.get("properties", {}).items():
            raw[n] = {names[k]: v for k, v in s.items() if k in names}
            raw[n]["required"] = n in schema.get("required", [])
            if s.get("type") in ("integer", "number"):
                raw[n]["type"] = "number"
            elif s.get("format") == "email":
                raw[n]["type"] = "email"
    else:
        raise ValueError("Requirements file must be .md, .txt, .json or .py")
    return {f: raw[n] for f in fields for n in raw if _key(f) == _key(n)}
