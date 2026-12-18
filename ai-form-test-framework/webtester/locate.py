"""Find page elements by what a person would call them ("Full name", "Create Account"), not by id.

Strategies, best first: exact label / aria-label / visible text, placeholder, name or id, then flexible
matches (all words contained, words within, fuzzy spelling). A flexible match is "healed": it still
works when a label is reworded or an id is renamed, and the report says so, so the wording can be fixed.
An ambiguous phrase is refused rather than guessed, and a miss lists the closest candidates."""
import re
from difflib import SequenceMatcher

EXACT = 85          # scores at or above this match the phrase as written; below it, the match is "healed"
SOURCE_SCORE = {"label": 100, "text": 100, "aria": 95, "placeholder": 90, "name": 85, "title": 85}


class NoMatch(LookupError):
    def __init__(self, phrase, suggestions):
        self.phrase, self.suggestions = phrase, suggestions
        hint = ("; did you mean: " + ", ".join(f'"{s}"' for s in suggestions)) if suggestions else ""
        super().__init__(f'no element matches "{phrase}"{hint}')


class Ambiguous(LookupError):
    def __init__(self, phrase, options):
        self.phrase, self.options = phrase, options
        super().__init__(f'"{phrase}" matches several elements equally well: ' + ", ".join(f'"{o}"' for o in options)
                         + "; use the full label")


def norm(text):
    """Lowercase words only: 'fullName', 'full_name' and 'Full Name *' all become 'full name'."""
    t = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(text or ""))
    t = re.sub(r"[^A-Za-z0-9]+", " ", t).lower()
    t = re.sub(r"\b(optional|required)\b", " ", t)
    return " ".join(t.split())


def display(cand):
    for src, raw in cand["texts"]:
        if raw and src in ("label", "text", "aria", "placeholder"):
            return " ".join(str(raw).split())
    return next((str(r) for _, r in cand["texts"] if r), "?")


def rank(phrase, cands):
    """[(score, how, candidate)] best first; empty when nothing is close enough."""
    p = norm(phrase)
    pw = set(p.split())
    scored = []
    for c in cands:
        best = (0, "")
        for src, raw in c["texts"]:
            t = norm(raw)
            if not t or not p:
                continue
            if t == p:
                sc, how = SOURCE_SCORE.get(src, 80), f"{src}, exact"
            else:
                tw = set(t.split())
                if pw <= tw:
                    sc, how = 70, f"{src}, contains the words"
                elif tw <= pw:
                    sc, how = 60, f"{src}, words within"
                else:
                    ratio = SequenceMatcher(None, p, t).ratio()
                    sc, how = (ratio * 60, f"{src}, fuzzy {ratio:.0%}") if ratio >= 0.6 else (0, "")
            if sc > best[0]:
                best = (sc, how)
        if best[0]:
            scored.append((best[0], best[1], c))
    scored.sort(key=lambda s: -s[0])
    return scored


def resolve(phrase, cands):
    """-> (candidate, how, healed). Raises NoMatch or Ambiguous."""
    scored = rank(phrase, cands)
    if not scored:
        raise NoMatch(phrase, suggest(phrase, cands))
    top = scored[0][0]
    tied = [s for s in scored if abs(s[0] - top) < 1e-9]
    if len(tied) > 1:
        raise Ambiguous(phrase, [display(s[2]) for s in tied][:5])
    score, how, cand = scored[0]
    return cand, how, score < EXACT


def suggest(phrase, cands, n=3):
    p = norm(phrase)
    near = []
    for c in cands:
        r = max((SequenceMatcher(None, p, norm(t)).ratio() for _, t in c["texts"] if norm(t)), default=0)
        near.append((r, display(c)))
    near.sort(key=lambda x: -x[0])
    return [name for r, name in near[:n] if r >= 0.3] or [name for _, name in near[:n]]
