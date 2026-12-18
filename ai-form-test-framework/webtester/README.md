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
| elements | the rest of the page: console/script errors, failed or 4xx/5xx requests, broken images and links (same-site GET only; log-out/delete links skipped), missing alt text, unnamed buttons, duplicate ids, `label for` pointing nowhere, missing title/lang/viewport/h1, skipped heading levels, http resources on https pages, sideways scrolling at 375 px |
| performance | page load over 3 cold loads; then a Locust load test (p50/p95/p99, throughput, error rate). The generated locustfile and CSVs are saved in the run folder |

Expected results come from the SRS; without one (black box), from constraints the HTML declares.
`inconclusive` means the tool could not tell, and is never counted as a pass.
Each run is saved alone in `results/runs/<id>/`: `report.json`, `run.log` (timestamped), `tests_io.txt` (inputs entered and outputs received for every test), `summary.txt`, `dashboard.html` (self-contained visual bug dashboard: open it in any browser, email it or archive it) and screenshots.

History and handover:

    python -m webtester --history [URL_PART]       list saved runs with pass rate
    python -m webtester --inspect RUN [--test TC007] [--status failed]
    python -m webtester --dashboard RUN|index      rebuild one run's dashboard, or the all-runs page (results/history.html)
    python -m webtester --archive RUN              zip a run into results/archive/
    python -m webtester URL --seed N               regenerate the same test data

The UI links the same things (Bug dashboard, Run log, Archive, All runs at /dashboard). The dashboard shows new and fixed bugs against the previous run of the same URL.

## Plain-English scenarios

Write checks the way a person would say them; boxes and buttons are found by label, placeholder or visible text (a reworded label is "healed" and reported), so renamed ids do not break them.

    python -m webtester URL --observe                       # what the tool sees: fields, buttons, rules, names to use
    python -m webtester URL --gen-scenarios my.scenario     # write a starter file for this form
    python -m webtester URL --scenarios my.scenario         # run it (only scenarios, unless --levels is given)
    python -m webtester URL --scenarios dir/ --grep @smoke --retries 1
    python -m webtester URL --scenarios my.scenario --ai    # AI reads free-form steps and judges "expect that ..." sentences

    Scenario: Under-age is rejected
      open the form
      fill "Age" with 17
      click "Create Account"
      expect "Age" is invalid

The step list and data tokens ({valid}, {email}, ...) are at the top of scenario.py. Also supported: `Background:` (shared first steps), `Scenario Outline:` with an `Examples:` table (`| age | state |` rows, `<age>` in steps), `Tags:` / `@tag` lines, `Severity:`.

- `--ai` (or the UI checkbox) uses local Ollama, else OPENAI_API_KEY. AI only turns a sentence into one of the known steps, picks between listed elements, or judges visible text; a missing or wrong answer gives "inconclusive" or an error, never a pass. Typed field values are never sent.
- AI decisions for a sentence on a given set of fields and buttons are cached in `results/ai_cache.json`, so reruns are repeatable and free; `--no-cache` ignores it.
- `--retries N` re-runs failed scenarios; a pass on retry is reported as flaky, not hidden.
- From Python or pytest: `webtester.check(url, "Scenario: ...\n  open the form\n ...")` returns the report dict.

Limits: one form per URL; multi-step wizards, logins, CAPTCHAs and file uploads are not driven.
Tests submit real data, so use a test environment.

Test data comes from Faker (letters-only names, safe example emails, rule-sized phones and passwords), checked against each field's rules. Every report stores its data_seed; pass the same seed to Session to reproduce a run. requirements.txt still lists streamlit and pandas (legacy dashboard scripts); the tester itself does not use them.
