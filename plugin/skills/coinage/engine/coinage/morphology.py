"""Morphology bank: reusable fragments from the general bank plus syllable-aware pieces of the project lexicon."""

from __future__ import annotations

import json
from pathlib import Path

from .phonetics import normalize, syllabify
from .store import Project

DATA = Path(__file__).parent / "data"

SOFT = set("lmnrvwy")
HARD = set("bdgkpqtxz")
AIRY = set("fhs")


def sound_impressions(fragment: str) -> list[str]:
    """Loose impression tags from letter texture. A weighting hint only."""
    letters = [c for c in fragment if c not in "aeiou"]
    if not letters:
        return ["airy", "elegant"]
    soft = sum(c in SOFT for c in letters) / len(letters)
    hard = sum(c in HARD for c in letters) / len(letters)
    airy = sum(c in AIRY for c in letters) / len(letters)
    tags = []
    if soft >= 0.5:
        tags += ["warm", "elegant"]
    if hard >= 0.5:
        tags += ["power", "technical"]
    if airy >= 0.4:
        tags.append("airy")
    return tags or ["neutral"]


def load_general_bank() -> dict[str, list[dict]]:
    """General heads and tails shipped with the engine."""
    return json.loads((DATA / "morph_bank.json").read_text(encoding="utf-8"))


def extract_fragments(word: str) -> list[tuple[str, str]]:
    """(text, position) pieces cut at syllable boundaries: heads from the start, tails from the end."""
    sylls = syllabify(word)
    w = normalize(word)
    out: set[tuple[str, str]] = set()
    if not w:
        return []
    if len(w) <= 6:
        out.add((w, "any"))
    if len(sylls) >= 2:
        out.add((sylls[0], "head"))
        out.add(("".join(sylls[:2]), "head"))
        # First syllable plus the next onset consonant ("thun" + "d") often reads as a strong head.
        nxt = sylls[1]
        if nxt and nxt[0] not in "aeiouy":
            out.add((sylls[0] + nxt[0], "head"))
        out.add((sylls[-1], "tail"))
        out.add(("".join(sylls[-2:]), "tail"))
    elif len(w) >= 5:
        out.add((w[:4], "head"))
    return [(text, pos) for text, pos in out if 2 <= len(text) <= 7 and text != w or pos == "any"]


def build_bank(project: Project) -> dict[str, int]:
    """Load the general bank and the project lexicon's fragments into the fragment table."""
    conn = project.conn
    bank = load_general_bank()
    added = {"general": 0, "project": 0}
    for position, key in (("head", "heads"), ("tail", "tails")):
        for item in bank[key]:
            cur = conn.execute(
                "INSERT OR IGNORE INTO fragment (text, position, impressions, source, weight) VALUES (?,?,?,?,?)",
                (item["text"], position, ",".join(item["impressions"]), "general", 0.6))
            added["general"] += cur.rowcount
    for row in project.rows("SELECT word, category, distance FROM lexicon"):
        tags = set(sound_impressions(normalize(row["word"])))
        if row["category"]:
            tags.add(row["category"])
        # Distant concepts get more weight: they are where unexpected names come from.
        weight = 1.0 + 0.15 * (row["distance"] or 0)
        for text, position in extract_fragments(row["word"]):
            cur = conn.execute(
                "INSERT OR IGNORE INTO fragment (text, position, impressions, source, weight) VALUES (?,?,?,?,?)",
                (text, position, ",".join(sorted(tags)), f"project:{row['word']}", weight))
            added["project"] += cur.rowcount
    conn.commit()
    project.log("morph", **added)
    return added


def fragments(project: Project, position: str) -> list[dict]:
    """Fragments usable at a position ('any' fits both)."""
    rows = project.rows("SELECT text, impressions, source, weight FROM fragment WHERE position IN (?, 'any')",
                        (position,))
    return [dict(row) for row in rows]
