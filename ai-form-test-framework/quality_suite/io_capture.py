"""
Records the input and output of every HTTP call a test makes through the `requests` library, so the dashboard can
show "what was sent / what came back" for each test (not just for failures).

Usage (from a conftest):
    io_capture.start()   # at the start of each test
    io_capture.take()    # after the test's call phase -> JSON string for the `io` column of test_results

Only method, URL, query/form/JSON bodies and the response status/body are stored. Request headers are never
stored (they can carry credentials) and bodies are truncated.
"""
import json
import time

import requests

_state = {"io": None}
_MAX_BODY = 1500
_MAX_CALLS = 20
_INPUT_KEYS = ("params", "data", "json")


def start():
    _state["io"] = []


def take() -> str:
    calls, _state["io"] = _state["io"] or [], None
    return json.dumps(calls, ensure_ascii=False, default=str)


def _short(value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= _MAX_BODY else text[:_MAX_BODY] + " ...[truncated]"


def _record(entry):
    calls = _state["io"]
    if calls is not None and len(calls) < _MAX_CALLS:
        calls.append(entry)


def _install():
    if getattr(requests.sessions.Session.request, "_io_capture", False):
        return
    original = requests.sessions.Session.request

    def request(self, method, url, **kw):
        entry = {"method": str(method).upper(), "url": str(url),
                 "input": {k: _short(kw[k]) for k in _INPUT_KEYS if kw.get(k) not in (None, "")}}
        started = time.perf_counter()
        try:
            resp = original(self, method, url, **kw)
        except Exception as e:
            entry.update(error=f"{type(e).__name__}: {e}"[:400], ms=round((time.perf_counter() - started) * 1000))
            _record(entry)
            raise
        entry.update(status=resp.status_code, ms=round((time.perf_counter() - started) * 1000),
                     output=_short(resp.text))
        _record(entry)
        return resp

    request._io_capture = True
    requests.sessions.Session.request = request


_install()
