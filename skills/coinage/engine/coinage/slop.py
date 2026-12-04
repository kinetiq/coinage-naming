"""Code-side slop signals. The slop judge agent gives the main verdict; these signals add the evidence a model
cannot see on its own: overused fragments, literal category words and closeness to the cold-model baseline."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from .phonetics import levenshtein, normalize, similarity

DATA = Path(__file__).parent / "data"


@lru_cache(maxsize=1)
def overused() -> dict:
    """The general overused-pattern dictionary."""
    return json.loads((DATA / "overused.json").read_text(encoding="utf-8"))


def _longest_common_substring(a: str, b: str) -> int:
    best = 0
    for i in range(len(a)):
        for j in range(i + best + 1, len(a) + 1):
            if a[i:j] in b:
                best = j - i
            else:
                break
    return best


def code_signals(name: str, literal_terms: list[str], baseline: list[str],
                 project_overused: dict[str, int] | None = None,
                 lexicon: list[str] | None = None, convergence: int = 0) -> tuple[int, list[str]]:
    """Slop points 0..100 from deterministic checks, with the reason for each.

    convergence: how many isolated generators produced this exact name. Three or more means the brief
    makes it an obvious answer."""
    w = normalize(name)
    data = overused()
    points, reasons = 0, []

    def hit(value: int, reason: str) -> None:
        nonlocal points
        points += value
        reasons.append(reason)

    for suffix, value in data["suffixes"].items():
        if w.endswith(suffix) and len(w) > len(suffix) + 2:
            hit(value, f"suffix -{suffix}")
            break
    for prefix, value in data["prefixes"].items():
        if w.startswith(prefix) and len(w) > len(prefix) + 2:
            hit(value, f"prefix {prefix}-")
            break
    for word, value in {**data["words"], **(project_overused or {})}.items():
        if w == word or (len(word) >= 4 and (w.startswith(word) or w.endswith(word))):
            hit(value, f"overused word '{word}'")
    for pattern, value in data["patterns"].items():
        if value and re.search(pattern[3:], w):
            hit(value, f"pattern {pattern[3:]}")
    literal = [t for t in (normalize(x) for x in literal_terms) if len(t) >= 4 and t in w]
    if literal:
        hit(min(35, 20 * len(literal)), f"literal category word: {', '.join(literal)}")
    for word in lexicon or []:
        # One letter off a real word reads as a typo ("Orchesdra"), not as a coinage.
        if len(word) >= 6 and word != w and abs(len(word) - len(w)) <= 1 and levenshtein(word, w) == 1:
            hit(30, f"misspelled real word '{word}'")
            break
    if re.search(r"(.{2,})\1", w):
        hit(15, "repeated chunk")
    if convergence >= 3:
        # Weaker evidence than the cold baseline: these agents all read the same rich brief, so agreement can
        # also mean the name fits. Shown to the user, lightly penalized.
        hit(min(15, 5 * (convergence - 2)), f"{convergence} isolated generators produced it")
    if baseline:
        best = max(baseline, key=lambda b: similarity(w, b))
        sim = similarity(w, best)
        if sim >= 0.9:
            hit(60, f"baseline match '{best}': cold models predict it")
        elif sim >= 0.75:
            hit(35, f"close to baseline '{best}'")
        elif _longest_common_substring(w, normalize(best)) >= 5:
            hit(15, f"shares a root with baseline '{best}'")
    return min(100, points), reasons


def final_slop(judge: float | None, code: float) -> int:
    """Combine the judge's 0..10 verdict with code points 0..100. Higher is worse.

    judge is the mean of the current judge opinions (store.slop_scores), so a borderline name with a second opinion
    is gated on the average of two isolated judges.

    The judge leads. Code evidence (overused fragments, baseline closeness) adds up to 35 points, mostly to names the
    judge rated clean, because those are the signals a model misses."""
    if judge is None:
        return int(round(code))
    return int(round(min(100.0, judge * 10 + 0.35 * code * (1 - judge / 10))))
