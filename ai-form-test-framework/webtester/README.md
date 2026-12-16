# Web tester

    python -m pip install -r requirements.txt
    python -m playwright install chromium
    python app_ui/app.py                      # UI at http://127.0.0.1:5050/
    python -m webtester URL --srs srs/registration_srs.md --junit out.xml   # CI
    python -m pytest tests -q                 # tests of the tester itself

| Level | What it checks |
|---|---|
| unit | each control's own validation, in the browser, without submitting |
| functional | real end-to-end submissions: valid, empty, each required field blank |
| api | the server's validation, replaying the real request with the browser bypassed |
| security | smoke checks only: reflected script, server errors on hostile input |
| accessibility | every control has a label |
| performance | page load over 3 cold loads; p95 latency and error rate under load |

Expected results come from the SRS; without one (black box), from constraints the HTML declares.
`inconclusive` means the tool could not tell, and is never counted as a pass.
Each run is saved alone in `results/runs/<id>/`.

Limits: one form per URL; multi-step wizards, logins, CAPTCHAs and file uploads are not driven.
Tests submit real data, so use a test environment.
