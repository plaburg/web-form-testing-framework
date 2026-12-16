"""Self-tests for the tester.  python -m pytest tests -q   (browser tests need the Chromium from `playwright install`)."""
import sys
import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "sample_app"))
from webtester.cases import field_cases, valid_value  # noqa: E402
from webtester.engine import Session, classify  # noqa: E402
from webtester.spec import load_rules  # noqa: E402

FIELDS = ["full_name", "email", "age", "password", "phone"]


def test_srs_rules_match_the_document():
    r = load_rules(ROOT / "srs/registration_srs.md", FIELDS)
    assert (r["age"]["min"], r["age"]["max"]) == (18, 100)
    assert (r["full_name"]["min_len"], r["full_name"]["max_len"]) == (2, 50)
    assert (r["phone"]["min_digits"], r["phone"]["required"]) == (10, False)


def test_table_columns_are_read_by_header():
    r = load_rules(ROOT / "srs/buggy_form_srs.md", ["username", "password"])
    assert r["password"]["type"] == "password" and r["password"]["min_len"] == 8
    assert r["username"]["pattern"] == "^[a-zA-Z0-9_]{3,20}$"


def test_python_reference_is_not_executed(tmp_path):
    f = tmp_path / "r.py"
    f.write_text("raise SystemExit('executed')\nVALIDATION_RULES = {'age': {'min': 1}}")
    assert load_rules(f, ["age"]) == {"age": {"min": 1}}


def test_boundary_values():
    field = {"name": "age", "tag": "input", "type": "number"}
    values = {v: e for _, _, v, e in field_cases(field, {"type": "number", "min": 18, "max": 100, "required": True})}
    assert values == {"": "reject", "17": "reject", "18": "accept", "100": "accept", "101": "reject", "abc": "reject"}
    assert valid_value(field, {"type": "number", "min": 18, "max": 100}) == "59"


@pytest.mark.parametrize("status,body,verdict", [
    (201, '{"status":"ok"}', "accept"), (200, '{"success":false}', "reject"), (422, "{}", "reject"),
    (500, "", "error"), (403, "", None)])
def test_server_verdicts(status, body, verdict):
    assert classify(status, "application/json", body) == verdict


@pytest.fixture(scope="module")
def site():
    from app import app
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


LEVELS = ("unit", "functional", "api", "security", "accessibility")


def failures(report):
    return {(r["level"], r["field"]) for r in report["results"] if r["status"] in ("failed", "error")}


def test_finds_only_the_known_gaps_in_the_good_form(site):
    rep = Session(site + "/", ROOT / "srs/registration_srs.md", LEVELS).run()
    assert failures(rep) == {("unit", "full_name"), ("api", "full_name")}


def test_finds_the_500_defect_and_stays_honest(site):
    rep = Session(site + "/buggy-form", ROOT / "srs/buggy_form_srs.md", LEVELS).run()
    assert ("functional", "") in failures(rep)
    assert not any(r["status"] == "passed" for r in rep["results"]
                   if r["level"] == "functional" and r["technique"] == "Required")


def test_black_box_passes_the_good_form(site):
    assert Session(site + "/", levels=LEVELS).run()["summary"]["failed"] == 0
