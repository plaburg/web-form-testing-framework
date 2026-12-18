"""
Pipeline step: AI-assisted edge-case generation (OpenRouter free model, rule-based fallback).

    py gen_ai_cases.py [A|B] [--refresh]

Reads results/feature_model_case<A|B>.json, writes results/ai_cases_case<A|B>.json and
tests_generated/test_ai_cases.py. Never fails the pipeline because of an AI problem: without a
reachable model the deterministic rule-based cases are generated instead.
"""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from ai_wrapper.case_generator import generate_cases, write_tests  # noqa: E402


def gen(case: str = "A", refresh: bool = False):
    doc = generate_cases(case, refresh=refresh)
    return write_tests(doc)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    gen(args[0].upper() if args else "A", refresh="--refresh" in sys.argv)
