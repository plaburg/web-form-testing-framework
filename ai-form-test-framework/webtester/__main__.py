"""CI entry point:  python -m webtester URL [--srs FILE] [--junit out.xml]"""
import argparse
import sys
from pathlib import Path

from .engine import LEVELS, Session, is_local
from .report import junit
from .summary import plain_summary


def main():
    ap = argparse.ArgumentParser(prog="webtester")
    ap.add_argument("url")
    ap.add_argument("--srs", help="requirements file; omit for black-box testing")
    ap.add_argument("--levels", default=",".join(LEVELS))
    ap.add_argument("--users", type=int, default=10)
    ap.add_argument("--seconds", type=int, default=10)
    ap.add_argument("--junit")
    ap.add_argument("--authorized", action="store_true", help="confirm you may test a non-local site")
    a = ap.parse_args()
    if not is_local(a.url) and not a.authorized:
        ap.error("non-local target: add --authorized if you have permission to submit test data to it")
    s = Session(a.url, a.srs, a.levels.split(","), a.users, a.seconds, progress=print)
    try:
        rep = s.run()
    except Exception as e:
        sys.exit(f"Run failed: {str(e).splitlines()[0]}")
    for w in rep["warnings"]:
        print("NOTE:", w)
    print(rep["summary"], "->", s.dir)
    text = plain_summary(rep)
    (s.dir / "summary.txt").write_text(text, encoding="utf-8")
    print("\n" + text)
    if a.junit:
        Path(a.junit).write_text(junit(rep), encoding="utf-8")
    sys.exit(1 if rep["summary"]["failed"] or rep["summary"]["error"] else 0)


if __name__ == "__main__":
    main()
