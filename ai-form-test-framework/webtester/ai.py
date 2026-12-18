"""AI help for the tester (switched on with --ai / the UI checkbox). Provider: OpenRouter free models.

Jobs, all constrained so the run stays repeatable and safe:
  pick       choose which listed element a phrase means (when the deterministic lookup found none)
  interpret  turn a free-form sentence into ONE step in the scenario grammar (never code)
  judge      decide whether a plain-English statement is true of the visible page text
  ask_json   one structured question, used by ai_cases.py (edge-case inputs) and insights.py (bug analysis)

Provider selection and fallbacks are the shared quality_suite/llm_client.py: OpenRouter FREE models when
OPENROUTER_API_KEY is set (LLM_PROVIDER=openrouter pins it), else local Ollama, else OpenAI.
Every failure returns None, and callers then report "inconclusive" or the normal error: a missing or wrong
AI answer can never turn into a pass.
Privacy: prompts contain element labels, the step sentence, field rules, test titles/expected/actual text and
up to 3000 characters of visible page text (which can echo submitted values). Use a local Ollama model
(LLM_PROVIDER=ollama) if that text must not leave this computer. Typed field values are never sent."""
import hashlib
import importlib.util
import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
complete_fn = None          # tests (or callers) may inject  fn(prompt, system, max_tokens) -> (text, provider)
_mod = None
# Action cache (like Stagehand / Shortest): what the AI decided for a sentence on a given set of fields and
# buttons is remembered, so a rerun gives the same answer without another model call. judge() is never
# cached, because its answer depends on the page.
use_cache = True
cache_file = ROOT / "results" / "ai_cache.json"
stats = {"calls": 0, "cached": 0}

GRAMMAR = """open the form | fill "Field" with "value" | clear "Field" | select "Option" from "Field" |
check "Field" | uncheck "Field" | click "Button" | submit the form | wait 2 seconds |
expect the page shows "text" | expect the page does not show "text" | expect no error message |
expect an error message | expect "Field" is invalid | expect "Field" is valid | expect the response is accepted |
expect the response is rejected | expect the response status is 200 | expect the url contains "text" """


def _complete():
    global _mod
    if complete_fn:
        return complete_fn
    if _mod is None:
        spec = importlib.util.spec_from_file_location("wt_llm_client", ROOT / "quality_suite" / "llm_client.py")
        _mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_mod)
    return _mod.complete


def provider():
    """Name of the usable AI provider, or 'none'."""
    try:
        if complete_fn:
            return "injected"
        _complete()
        return _mod.active_provider()
    except Exception:
        return "none"


def _ask(prompt, system, max_tokens=300):
    try:
        text, _ = _complete()(prompt, system, max_tokens)
        return text
    except Exception:
        return None


def _json(text):
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    try:
        return json.loads(m.group(0)) if m else None
    except ValueError:
        return None


def ask_json(prompt, system="You assist a web-form test tool. Answer ONLY with one JSON object, no prose.", max_tokens=1500):
    """One structured question. Returns (obj, label): obj is a dict or None; label names the model that answered
    (or the reason there was no answer). Never raises."""
    try:
        text, label = _complete()(prompt, system, max_tokens)
    except Exception as e:
        return None, f"error: {type(e).__name__}"
    obj = _json(text)
    return (obj if isinstance(obj, dict) else None), (label or "no answer")


def _cached(kind, parts, compute):
    """compute() -> value or None; a non-None value is stored under a hash of (kind, parts)."""
    key = hashlib.sha1(json.dumps([kind, parts], sort_keys=True, default=str).encode()).hexdigest()
    store = {}
    if use_cache:
        try:
            store = json.loads(cache_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            store = {}
        if key in store:
            stats["cached"] += 1
            return store[key]
    value = compute()
    stats["calls"] += 1
    if use_cache and value is not None:
        store[key] = value
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(store, indent=1), encoding="utf-8")
        except OSError:
            pass
    return value


SYSTEM = "You assist a web-form test tool. Answer ONLY with the JSON object requested, no prose."


def pick(phrase, names, kind="element"):
    """Index into names that best matches phrase, or None."""
    if not names:
        return None
    listing = "\n".join(f"{i}: {n}" for i, n in enumerate(names))

    def ask():
        data = _json(_ask(f'Which {kind} on a web form does "{phrase}" refer to?\n{listing}\n'
                          'Reply {"index": N}, or {"index": null} if none clearly matches.', SYSTEM, 60))
        i = data.get("index") if data else None
        return i if isinstance(i, int) and 0 <= i < len(names) else None
    i = _cached("pick", [phrase, list(names), kind], ask)
    return i if isinstance(i, int) and 0 <= i < len(names) else None


def interpret(sentence, fields, buttons):
    """Up to three scenario-grammar steps for a free-form sentence (e.g. "put A in X and B in Y"), or None."""
    def ask():
        data = _json(_ask(f'Sentence: "{sentence}"\nForm fields: {fields}\nButtons: {buttons}\n'
                          f"Allowed step forms:\n{GRAMMAR}\n"
                          'Reply {"steps": ["<allowed step form>", ...]} with one entry per action in the sentence, '
                          'in order, at most 3, each exactly one allowed step form using the real field and button '
                          'names; or {"steps": null} if the sentence cannot be expressed that way. '
                          "Do not invent values the sentence does not give.", SYSTEM, 300))
        steps = data.get("steps") if data else None
        if isinstance(steps, str):
            steps = [steps]
        if not isinstance(steps, list):
            return None
        steps = [s.strip() for s in steps if isinstance(s, str) and s.strip()][:3]
        return steps or None
    return _cached("interpret2", [sentence, list(fields), list(buttons)], ask)



def judge(statement, page_text, url=""):
    """(True|False|None, reason). None means the AI could not tell."""
    data = _json(_ask(f"Page URL: {url}\nVisible page text:\n{page_text[:3000]}\n\nStatement: {statement}\n"
                      'Is the statement true of this page? Reply {"verdict": "true"|"false"|"unknown", '
                      '"reason": "<one short sentence>"}', SYSTEM, 150))
    if not data:
        return None, "the AI gave no usable answer"
    v = str(data.get("verdict", "")).lower()
    reason = str(data.get("reason", ""))[:200]
    return (True if v == "true" else False if v == "false" else None), reason
