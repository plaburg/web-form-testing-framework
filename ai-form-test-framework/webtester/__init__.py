"""Web form tester. If a project-local .tools folder exists, the browser and temp files stay inside it."""
import os
from pathlib import Path

_tools = Path(__file__).resolve().parents[2] / ".tools"
if (_tools / "browsers").is_dir():
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_tools / "browsers"))
    (_tools / "tmp").mkdir(exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = str(_tools / "tmp")


def check(url, scenarios, ai=False, srs=None, **options):
    """Run plain-English scenarios (a string of scenario text, a file or a folder) against the form at url and return
    the report dict. For use inside pytest or a script, in the spirit of ZeroStep / Shortest:

        rep = webtester.check(URL, '''
        Scenario: Age under 18 is rejected
          open the form
          fill "Age" with 17
          click "Create Account"
          expect "Age" is invalid
        ''')
        assert rep["summary"]["failed"] == 0
    """
    from .engine import Session
    return Session(url, srs, ("scenario",), scenarios=scenarios, use_ai=ai, **options).run()
