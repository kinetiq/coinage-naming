"""Rude-word check: names that are, sound like, start or end with a rude English word.

The word list and its two tiers are in data/rude_words.txt. A name that is a rude word or sounds like one is
filtered. A name that only starts with, ends with or contains one is kept with a warning, because many ordinary
words do too (Button, Cocktail) and a person should decide.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from .phonetics import levenshtein, normalize, sound_spelling

DATA = Path(__file__).parent / "data"

# Pairs of sounds that are easy to confuse. One swap of these makes a sound-alike ("Pondage" for "bondage").
NEAR_SOUNDS = {frozenset(p) for p in ["bp", "dt", "gk", "vf", "sz", "mn", "ie", "ao", "ou", "ui"]}

# Length limits, tuned on a 5,000-name run. Looser rules flagged Tick (dick), Tide (tit), Base (booze) and Com (cum).
MIN_AFFIX = 4          # strong words this long match at the start or end of a name
MIN_CONTAINED = 5      # strong words this long match anywhere inside a name
MIN_NEAR_SOUND = 5     # sound spellings this long allow one near-sound swap
MIN_ONE_EDIT = 6       # sound spellings this long allow any single edit


@lru_cache(maxsize=1)
def words() -> dict[str, list[str]]:
    """The word list by tier: {'strong': [...], 'short': [...]}."""
    tiers: dict[str, list[str]] = {"strong": [], "short": []}
    tier = None
    for line in (DATA / "rude_words.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            tier = line.strip("[]")
            continue
        if tier in tiers:
            tiers[tier].append(normalize(line))
    return tiers


@lru_cache(maxsize=1)
def _strong_sounds() -> list[tuple[str, str]]:
    return [(w, sound_spelling(w)) for w in words()["strong"]]


def _near_swap(a: str, b: str) -> bool:
    """True when a and b differ by one swap of a similar sound (b/p, d/t, a close vowel)."""
    if len(a) != len(b):
        return False
    diff = [(x, y) for x, y in zip(a, b) if x != y]
    return len(diff) == 1 and frozenset(diff[0]) in NEAR_SOUNDS


def _sounds_like(sound: str, word_sound: str) -> bool:
    if sound == word_sound:
        return True
    if len(word_sound) >= MIN_NEAR_SOUND and _near_swap(sound, word_sound):
        return True
    return (len(word_sound) >= MIN_ONE_EDIT and abs(len(sound) - len(word_sound)) <= 1
            and levenshtein(sound, word_sound) == 1)


def check(name: str) -> list[tuple[str, str]]:
    """Every hit as (kind, word). kind is one of: is, sounds like, starts with, ends with, contains."""
    norm, sound = normalize(name), sound_spelling(name)
    if not norm:
        return []
    hits = [("is", w) for w in words()["short"] if norm == w]
    for w, ws in _strong_sounds():
        if norm == w:
            hits.append(("is", w))
        elif _sounds_like(sound, ws):
            hits.append(("sounds like", w))
        elif len(w) >= MIN_AFFIX and norm.startswith(w):
            hits.append(("starts with", w))
        elif len(w) >= MIN_AFFIX and norm.endswith(w):
            hits.append(("ends with", w))
        elif len(w) >= MIN_CONTAINED and w in norm:
            hits.append(("contains", w))
    return hits


def assess(name: str) -> tuple[str, str]:
    """(filter reason, warning) for a name. Each is '' when there is nothing to report.

    The filter reason comes from 'is' and 'sounds like' hits; the warning from the rest."""
    hits = check(name)
    block = [f"{kind} '{w}'" for kind, w in hits if kind in ("is", "sounds like")]
    warn = [f"{kind} '{w}'" for kind, w in hits if kind not in ("is", "sounds like")]
    return "; ".join(block), ("rude word: " + "; ".join(warn)) if warn else ""
