"""
LLM wrapper shared by the whole framework: AI test-case generation, root-cause analysis,
AI run reports and the web tester's optional AI steps.

Provider order (LLM_PROVIDER=auto, the default):
  1. Ollama      -- if a local Ollama server answers at OLLAMA_URL
  2. OpenRouter  -- if OPENROUTER_API_KEY is set (FREE models only, see below)
  3. OpenAI      -- if OPENAI_API_KEY is set
  4. None        -- callers fall back to deterministic / rule-based behaviour
Set LLM_PROVIDER=openrouter (or ollama / openai / none) to pin one provider.

OpenRouter
  * OPENROUTER_MODEL is a comma-separated preference list. Only free models are ever called
    (ids ending in ":free", or the "openrouter/free" router); anything else in the list is
    ignored unless OPENROUTER_ALLOW_PAID=1. "openrouter/free" is appended as a last resort
    (disable with OPENROUTER_FREE_ROUTER=0).
  * Free models are frequently rate-limited upstream (HTTP 429), so each model is tried in turn,
    Retry-After is honoured, and the whole attempt is bounded by LLM_BUDGET seconds.
  * Several free models are "reasoning" models that spend max_tokens on hidden thinking and then
    return an empty answer. max_tokens is therefore raised to OPENROUTER_MIN_TOKENS and the
    reasoning effort is set with OPENROUTER_REASONING (low|medium|high|off).

complete(prompt, system, max_tokens)      -> (text, provider_label)   NEVER raises:
complete_json(prompt, system, max_tokens) -> (obj, provider_label)    on any failure the first item
                                                                      is None so test runs are never
                                                                      interrupted by an AI outage.
info() reports the providers/models in use and call statistics (used by the AI report).
"""
import json
import os
import re
import sys
import time

import requests


def _load_dotenv():
    """Read KEY=VALUE lines from the project's .env (git-ignored) without overriding real environment variables."""
    from pathlib import Path
    for d in Path(__file__).resolve().parents[:3]:
        f = d / ".env"
        if f.is_file():
            for line in f.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
            return


_load_dotenv()
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.2")
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "60"))

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
FREE_ROUTER = "openrouter/free"
DEFAULT_FREE_MODELS = (
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "z-ai/glm-5.3:free",
    "nvidia/nemotron-3.5-lightning:free",
)

STATS = {"calls": 0, "ok": 0, "failed": 0, "prompt_tokens": 0, "completion_tokens": 0,
         "by_model": {}, "last_model": None, "last_error": None}
_warned = set()


class LLMAuthError(RuntimeError):
    """The provider rejected the API key; trying other models cannot help."""


def _log(msg):
    print(f"[llm_client] {msg}", file=sys.stderr)


def _warn_once(msg):
    if msg not in _warned:
        _warned.add(msg)
        _log(msg)


# --------------------------------------------------------------------------- OpenRouter
def is_free_model(model: str) -> bool:
    m = (model or "").strip()
    return m == FREE_ROUTER or m.endswith(":free")


def openrouter_models() -> list:
    """The ordered list of free models that will be tried."""
    raw = os.environ.get("OPENROUTER_MODEL", "")
    requested = [m.strip() for m in raw.split(",") if m.strip()] or list(DEFAULT_FREE_MODELS)
    allow_paid = os.environ.get("OPENROUTER_ALLOW_PAID", "0") == "1"
    models = []
    for m in requested:
        if is_free_model(m) or allow_paid:
            if m not in models:
                models.append(m)
        else:
            _warn_once(f"ignoring non-free model '{m}' (set OPENROUTER_ALLOW_PAID=1 to allow paid models)")
    if os.environ.get("OPENROUTER_FREE_ROUTER", "1") != "0" and FREE_ROUTER not in models:
        models.append(FREE_ROUTER)
    return models or [FREE_ROUTER]


def _safe_json(resp):
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _retry_after(resp, data) -> float:
    try:
        return float(resp.headers.get("Retry-After"))
    except (TypeError, ValueError):
        pass
    meta = ((data.get("error") or {}).get("metadata") or {}) if isinstance(data.get("error"), dict) else {}
    try:
        return float(meta.get("retry_after_seconds"))
    except (TypeError, ValueError):
        return 0.0


def _message_text(data) -> str:
    try:
        content = data["choices"][0]["message"].get("content")
    except (KeyError, IndexError, TypeError, AttributeError):
        return ""
    if isinstance(content, list):  # some providers return content parts
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return (content or "").strip()


def _record(model, ok, data=None, error=None):
    STATS["calls"] += 1
    STATS["ok" if ok else "failed"] += 1
    if model:
        slot = STATS["by_model"].setdefault(model, {"ok": 0, "failed": 0})
        slot["ok" if ok else "failed"] += 1
    if ok:
        STATS["last_model"] = model
        usage = (data or {}).get("usage") or {}
        STATS["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
        STATS["completion_tokens"] += int(usage.get("completion_tokens") or 0)
    else:
        STATS["last_error"] = error


def _call_openrouter(prompt: str, system: str, max_tokens: int):
    """Returns (text, model_that_answered). Raises on total failure."""
    key = os.environ["OPENROUTER_API_KEY"]
    models = openrouter_models()
    timeout = float(os.environ.get("LLM_TIMEOUT", str(TIMEOUT)))
    deadline = time.monotonic() + float(os.environ.get("LLM_BUDGET", "120"))
    floor = int(os.environ.get("OPENROUTER_MIN_TOKENS", "1500"))
    effort = os.environ.get("OPENROUTER_REASONING", "low").lower()
    headers = {
        "Authorization": f"Bearer {key}",
        "HTTP-Referer": os.environ.get("OPENROUTER_REFERER", "https://github.com/ai-form-test-framework"),
        "X-Title": "AI Form Test Framework",
    }
    last = "no attempt made"
    skipped = set()
    for rnd in range(max(1, int(os.environ.get("OPENROUTER_ROUNDS", "2")))):
        wait = 0.0
        for model in models:
            if model in skipped:
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 1:
                raise RuntimeError(f"time budget exhausted; last problem: {last}")
            body = {"model": model, "temperature": 0.2, "max_tokens": max(int(max_tokens), floor),
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
            if effort != "off":
                body["reasoning"] = {"effort": effort, "exclude": True}
            try:
                r = requests.post(OPENROUTER_URL, headers=headers, json=body, timeout=min(timeout, remaining))
            except requests.RequestException as e:
                last = f"{model}: {type(e).__name__}"
                _record(model, False, error=last)
                continue
            data = _safe_json(r)
            status = r.status_code
            err = data.get("error")
            if err and status == 200:  # OpenRouter can report upstream failures inside a 200 body
                code = err.get("code") if isinstance(err, dict) else None
                status = int(code) if str(code).isdigit() else 502
            detail = (err.get("message") if isinstance(err, dict) else str(err or ""))[:160]

            if status in (401, 403):
                raise LLMAuthError(f"OpenRouter rejected the API key (HTTP {status}). {detail}")
            if status in (400, 402, 404):  # model removed / not usable for this key: never retry it
                skipped.add(model)
                last = f"{model}: HTTP {status} {detail}"
                _record(model, False, error=last)
                continue
            if status == 408 or status == 429 or status >= 500:
                last = f"{model}: HTTP {status} {detail}"
                _record(model, False, error=last)
                wait = max(wait, _retry_after(r, data))
                continue

            text = _message_text(data)
            if text:
                served = data.get("model") or model  # the router reports the model it really used
                _record(served, True, data)
                return text, served
            finish = ((data.get("choices") or [{}])[0] or {}).get("finish_reason")
            last = f"{model}: empty answer (finish_reason={finish})"
            _record(model, False, error=last)
        if len(skipped) == len(models):
            break
        time.sleep(max(0.0, min(max(wait, 2.0 * (rnd + 1)), 10.0, deadline - time.monotonic() - 1)))
    raise RuntimeError(last)


# --------------------------------------------------------------------------- other providers
def _ollama_up() -> bool:
    try:
        return requests.get(f"{OLLAMA_URL}/api/tags", timeout=1.0).status_code == 200
    except Exception:
        return False


def _call_langchain_openai(prompt: str, system: str, max_tokens: int) -> str:
    try:
        from langchain_openai import ChatOpenAI
        from langchain_core.messages import SystemMessage, HumanMessage
        chat = ChatOpenAI(model=OPENAI_MODEL, max_tokens=max_tokens, temperature=0.2)
        resp = chat.invoke([SystemMessage(content=system), HumanMessage(content=prompt)])
        return resp.content.strip()
    except Exception:
        return _call_openai_direct(prompt, system, max_tokens)


def _call_openai_direct(prompt: str, system: str, max_tokens: int) -> str:
    r = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
        json={
            "model": OPENAI_MODEL,
            "max_tokens": max_tokens,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
        },
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()


def _call_ollama(prompt: str, system: str) -> str:
    r = requests.post(
        f"{OLLAMA_URL}/api/chat",
        json={
            "model": OLLAMA_MODEL,
            "stream": False,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
        },
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    return r.json()["message"]["content"].strip()


# --------------------------------------------------------------------------- public API
def active_provider() -> str:
    choice = os.environ.get("LLM_PROVIDER", "auto").lower()
    if choice == "none":
        return "none"
    if choice in ("ollama", "langchain-ollama"):
        return "ollama" if _ollama_up() else "none"
    if choice == "openrouter":
        return "openrouter" if os.environ.get("OPENROUTER_API_KEY") else "none"
    if choice in ("openai", "langchain", "langchain-openai"):
        return "openai" if os.environ.get("OPENAI_API_KEY") else "none"
    if _ollama_up():
        return "ollama"
    if os.environ.get("OPENROUTER_API_KEY"):
        return "openrouter"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    return "none"


def complete(prompt: str, system: str = "You are a concise QA assistant.", max_tokens: int = 400):
    provider = active_provider()
    try:
        if provider == "ollama":
            return _call_ollama(prompt, system), "ollama"
        if provider == "openrouter":
            text, model = _call_openrouter(prompt, system, max_tokens)
            return text, f"openrouter:{model}"
        if provider == "openai":
            return _call_langchain_openai(prompt, system, max_tokens), "openai (langchain/direct)"
    except Exception as e:
        STATS["last_error"] = str(e)
        _log(f"provider '{provider}' failed ({e}); caller will use its fallback.")
    return None, "none"


def extract_json(text):
    """First JSON object/array inside an LLM reply (tolerates ``` fences and surrounding chatter), else None."""
    if not text:
        return None
    t = text.strip()
    t = re.sub(r"^```[a-zA-Z]*\s*|\s*```\s*$", "", t)
    try:
        return json.loads(t)
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    for i, ch in enumerate(t):
        if ch in "{[":
            try:
                return decoder.raw_decode(t[i:])[0]
            except ValueError:
                continue
    return None


def complete_json(prompt: str, system: str = "You are a concise QA assistant. Reply with JSON only.",
                  max_tokens: int = 2000):
    """Like complete() but parses the reply; one automatic retry if the model answered with non-JSON."""
    text, label = complete(prompt, system, max_tokens)
    obj = extract_json(text)
    if obj is None and text:
        text, label = complete(prompt + "\n\nYour previous reply was not valid JSON. Reply with ONLY the JSON, "
                               "no prose, no markdown fences.", system, max_tokens)
        obj = extract_json(text)
    return obj, label


def info() -> dict:
    prov = active_provider()
    return {"provider": prov,
            "models": openrouter_models() if prov == "openrouter" else [],
            **{k: (dict(v) if isinstance(v, dict) else v) for k, v in STATS.items()}}
