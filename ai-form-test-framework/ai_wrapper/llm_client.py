"""
LLM access for the ai_wrapper package. The implementation (OpenRouter free models, Ollama, OpenAI,
fallbacks, statistics) lives in quality_suite/llm_client.py and is shared by the whole framework.

complete(prompt, system, max_tokens)  -> str | None      plain text, None when no AI answer is available
ask(prompt, system, max_tokens)       -> (text, label)   same, plus which provider/model answered
ask_json(prompt, system, max_tokens)  -> (obj, label)    parsed JSON reply (obj is None on failure)
"""
import importlib.util
import os

_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "quality_suite", "llm_client.py"))
_spec = importlib.util.spec_from_file_location("qs_llm_client", _PATH)
_impl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_impl)

active_provider = _impl.active_provider
info = _impl.info
extract_json = _impl.extract_json


def ask(prompt, system="You are a concise QA assistant.", max_tokens=400):
    return _impl.complete(prompt, system, max_tokens)


def ask_json(prompt, system="You are a concise QA assistant. Reply with JSON only.", max_tokens=2000):
    return _impl.complete_json(prompt, system, max_tokens)


def complete(prompt, system="You are a concise QA assistant.", max_tokens=400):
    text, _ = _impl.complete(prompt, system, max_tokens)
    return text
