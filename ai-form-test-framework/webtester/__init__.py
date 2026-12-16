"""Web form tester. If a project-local .tools folder exists, the browser and temp files stay inside it."""
import os
from pathlib import Path

_tools = Path(__file__).resolve().parents[2] / ".tools"
if (_tools / "browsers").is_dir():
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_tools / "browsers"))
    (_tools / "tmp").mkdir(exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = str(_tools / "tmp")
