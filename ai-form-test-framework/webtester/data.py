"""Realistic test data with Faker. Callers check every candidate against the field's rules,
so a value is only used if it is valid; deterministic fallbacks live in cases.py."""
import re

from faker import Faker


def make_fake(seed):
    fake = Faker()
    fake.seed_instance(seed)
    return fake


def is_email(field, rule):
    return (rule.get("type") or field["type"]) == "email" or "email" in field["name"].lower()


def is_person_name(field, rule):
    name = field["name"].lower()
    kind = rule.get("type") or field["type"]
    return "name" in name and "user" not in name and kind in ("text", "")


def person_name(fake):
    """Letters and spaces only, so name rules that forbid digits or symbols are respected."""
    return re.sub(r"[^A-Za-z ]", "", f"{fake.first_name()} {fake.last_name()}").strip()


def candidates(field, rule, fake):
    """Plausible values for a field, best first."""
    name = field["name"].lower()
    kind = rule.get("type") or field["type"]
    out = []
    if is_email(field, rule):
        out.append(fake.safe_email())
    if kind == "tel" or "phone" in name or "min_digits" in rule:
        digits = rule.get("min_digits", 10)
        out.append(fake.numerify("9" + "#" * (digits - 1)))
    if kind == "password":
        out.append(fake.password(length=max(rule.get("min_len", 0), 12), special_chars=False))
    if "user" in name:
        out.append(re.sub(r"[^A-Za-z0-9_]", "", fake.user_name())[:20])
    elif is_person_name(field, rule):
        out.append(person_name(fake))
    if "address" in name:
        out.append(fake.street_address())
    if field["tag"] == "textarea" or "comment" in name or "message" in name:
        out.append(fake.sentence())
    return [c for c in out if c]
