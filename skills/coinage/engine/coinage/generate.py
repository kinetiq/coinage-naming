"""Deterministic generation strategies. Cheap volume: thousands of names per second, all with provenance."""

from __future__ import annotations

import json
import random
import zlib
from dataclasses import dataclass, field
from typing import Callable

from . import morphology
from .phonetics import _cluster_ok, normalize, phon_key, syllabify
from .store import Project, utc_now

LINK_VOWELS = "aoie"
END_VOWELS = "aoie"
VOWEL_SWAPS = {"a": "eo", "e": "ai", "i": "ey", "o": "au", "u": "oa", "y": "i"}
CONSONANT_SWAPS = {"c": "k", "k": "c", "s": "z", "z": "s", "f": "v", "v": "f", "t": "d", "d": "t", "m": "n",
                   "n": "m", "l": "r", "r": "l", "b": "p", "p": "b", "g": "k"}


@dataclass
class Draft:
    """A generated name before storage."""

    name: str
    strategy: str
    sources: list[str] = field(default_factory=list)
    parents: list[int] = field(default_factory=list)
    rationale: str = ""
    generator: str = "engine"
    direction: str = ""


def smooth_join(a: str, b: str, rng: random.Random) -> str:
    """Join two fragments so the seam is sayable."""
    a, b = normalize(a), normalize(b)
    if not a or not b:
        return a + b
    if a[-1] == b[0]:
        return a + b[1:]
    a_vowel, b_vowel = a[-1] in "aeiouy", b[0] in "aeiouy"
    if a_vowel and b_vowel:
        return a[:-1] + b if len(a) > 2 else a + b[1:]
    if not a_vowel and not b_vowel:
        # Measure the full consonant run across the seam.
        left = len(a) - len(a.rstrip("bcdfghjklmnpqrstvwxz"))
        right = len(b) - len(b.lstrip("bcdfghjklmnpqrstvwxz"))
        cluster = a[len(a) - left:] + b[:right]
        if not _cluster_ok(cluster, at_start=False, at_end=False) or len(cluster) > 3:
            return a + rng.choice(LINK_VOWELS) + b
    return a + b


def _weighted(items: list[dict], wanted: set[str], rng: random.Random, k: int) -> list[dict]:
    if not items:
        return []
    weights = []
    for item in items:
        tags = set(filter(None, item["impressions"].split(",")))
        weights.append(item["weight"] * (1 + 0.6 * len(tags & wanted)))
    return rng.choices(items, weights=weights, k=k)


def recombine(project: Project, n: int, rng: random.Random, wanted: set[str]) -> list[Draft]:
    """Project heads with all tails: the lexicon's own sounds with endings from anywhere."""
    heads = [f for f in morphology.fragments(project, "head") if f["source"] != "general"]
    tails = morphology.fragments(project, "tail")
    out = []
    for head, tail in zip(_weighted(heads, wanted, rng, n), _weighted(tails, wanted, rng, n)):
        name = smooth_join(head["text"], tail["text"], rng)
        out.append(Draft(name, "recombination", [head["source"], tail["source"]]))
    return out


def weighted_random(project: Project, n: int, rng: random.Random, wanted: set[str]) -> list[Draft]:
    """Any head with any tail, weighted by impression fit with the brief's personality."""
    heads, tails = morphology.fragments(project, "head"), morphology.fragments(project, "tail")
    out = []
    for head, tail in zip(_weighted(heads, wanted, rng, n), _weighted(tails, wanted, rng, n)):
        out.append(Draft(smooth_join(head["text"], tail["text"], rng), "weighted_random",
                         [head["source"], tail["source"]]))
    return out


def blend(a: str, b: str) -> str | None:
    """Portmanteau of two words: shared-sound overlap first, then a syllable splice."""
    a, b = normalize(a), normalize(b)
    if len(a) < 3 or len(b) < 3 or a == b:
        return None
    for k in range(min(len(a), len(b)) - 1, 1, -1):
        if a[-k:] == b[:k]:
            return a + b[k:]
    sa, sb = syllabify(a), syllabify(b)
    if len(sa) >= 2:
        return "".join(sa[:-1]) + (sb[-1] if len(sb) >= 2 else b)
    if len(sb) >= 2:
        return a + "".join(sb[1:])
    return None


def portmanteau(words: list[dict], n: int, rng: random.Random) -> list[Draft]:
    """Blends of lexicon pairs, biased toward pairs from different categories."""
    out: list[Draft] = []
    if len(words) < 2:
        return out
    tries = 0
    while len(out) < n and tries < n * 6:
        tries += 1
        a, b = rng.sample(words, 2)
        if a["category"] == b["category"] and rng.random() < 0.6:
            continue
        name = blend(a["word"], b["word"])
        if name and len(syllabify(name)) <= 4:
            out.append(Draft(name, "portmanteau", [a["word"], b["word"]]))
    return out


def mutate_name(name: str, rng: random.Random) -> str:
    """One small sound change: vowel swap, consonant swap, ending vowel, or dropped letter."""
    w = normalize(name)
    if len(w) < 3:
        return w
    move = rng.choice(("vowel", "consonant", "ending", "drop"))
    idx = list(range(len(w)))
    rng.shuffle(idx)
    if move == "vowel":
        for i in idx:
            if w[i] in VOWEL_SWAPS:
                return w[:i] + rng.choice(VOWEL_SWAPS[w[i]]) + w[i + 1:]
    if move == "consonant":
        for i in idx[1:] if idx[0] == 0 else idx:
            if w[i] in CONSONANT_SWAPS and i > 0:
                return w[:i] + CONSONANT_SWAPS[w[i]] + w[i + 1:]
    if move == "ending":
        return w[:-1] + rng.choice(END_VOWELS) if w[-1] in "aeiouy" else w + rng.choice(END_VOWELS)
    i = rng.randrange(1, len(w) - 1)
    return w[:i] + w[i + 1:]


def mutation(seeds: list[tuple[str, list[int], list[str]]], n: int, rng: random.Random) -> list[Draft]:
    """Mutations of seed names. Seeds are (name, parent ids, sources)."""
    out = []
    for _ in range(n if seeds else 0):
        name, parents, sources = rng.choice(seeds)
        out.append(Draft(mutate_name(name, rng), "mutation", sources or [name], parents))
    return out


def truncation(words: list[dict], rng: random.Random) -> list[Draft]:
    """Clip words at syllable boundaries, sometimes with an open vowel ending."""
    out = []
    for item in words:
        sylls = syllabify(item["word"])
        for k in range(1, len(sylls)):
            clip = "".join(sylls[:k])
            if len(clip) >= 3:
                out.append(Draft(clip, "truncation", [item["word"]]))
                if clip[-1] not in "aeiouy":
                    out.append(Draft(clip + rng.choice(END_VOWELS), "truncation", [item["word"]]))
    return out


def compound(words: list[dict], n: int, rng: random.Random) -> list[Draft]:
    """Two short real words joined: the 'Thundersheet' move."""
    short = [w for w in words if 3 <= len(normalize(w["word"])) <= 7 and " " not in w["word"]]
    out: list[Draft] = []
    if len(short) < 2:
        return out
    for _ in range(n):
        a, b = rng.sample(short, 2)
        out.append(Draft(normalize(a["word"]) + normalize(b["word"]), "compound", [a["word"], b["word"]]))
    return out


def lift(words: list[dict]) -> list[Draft]:
    """Real lexicon words used as names as-is (dictionary discovery)."""
    return [Draft(w["word"], "dictionary_lift", [w["word"]]) for w in words
            if " " not in w["word"].strip() and 3 <= len(normalize(w["word"])) <= 12]


DEFAULT_MIX = {"recombination": 0.22, "weighted_random": 0.2, "portmanteau": 0.22, "compound": 0.14,
               "mutation": 0.1, "truncation": 0.07, "dictionary_lift": 0.05}


def personality_tags(project: Project) -> set[str]:
    """Impression tags the brief asks for."""
    brief = project.brief()
    tags = brief.get("impressions") or brief.get("personality") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",")]
    return {t.lower() for t in tags}


def generate(project: Project, n: int, mix: dict[str, float] | None = None, seed: int | None = None,
             lexicon_filter: Callable[[dict], bool] | None = None) -> list[Draft]:
    """Run every code strategy with a share of n. Returns drafts; store them with add_candidates."""
    mix = mix or DEFAULT_MIX
    rng = random.Random(seed if seed is not None else zlib.crc32(f"{project.slug}:{project.round}".encode()))
    wanted = personality_tags(project)
    words = [dict(r) for r in project.rows("SELECT word, category, distance FROM lexicon")]
    if lexicon_filter:
        words = [w for w in words if lexicon_filter(w)]
    total = sum(mix.values())
    share = {k: int(n * v / total) for k, v in mix.items()}
    drafts: list[Draft] = []
    if share.get("recombination"):
        drafts += recombine(project, share["recombination"], rng, wanted)
    if share.get("weighted_random"):
        drafts += weighted_random(project, share["weighted_random"], rng, wanted)
    if share.get("portmanteau"):
        drafts += portmanteau(words, share["portmanteau"], rng)
    if share.get("compound"):
        drafts += compound(words, share["compound"], rng)
    if share.get("truncation"):
        drafts += rng.sample(t := truncation(words, rng), min(len(t), share["truncation"]))
    if share.get("dictionary_lift"):
        lifted = lift(words)
        drafts += rng.sample(lifted, min(len(lifted), share["dictionary_lift"]))
    if share.get("mutation"):
        seeds = [(d.name, d.parents, d.sources) for d in drafts[: max(1, len(drafts) // 3)]]
        drafts += mutation(seeds, share["mutation"], rng)
    return drafts


def add_candidates(project: Project, drafts: list[Draft]) -> dict[str, int]:
    """Store drafts. Exact duplicates (same normalized spelling) are counted and skipped."""
    rnd, now = project.round, utc_now()
    added = dupes = empty = 0
    for d in drafts:
        norm = normalize(d.name)
        if not norm:
            empty += 1
            continue
        display = d.name.strip() if d.generator != "engine" else norm.capitalize()
        cur = project.conn.execute(
            "INSERT OR IGNORE INTO candidate (name, norm, phon_key, strategy, sources_json, parents_json, rationale,"
            " round, generator, status, direction, created_at) VALUES (?,?,?,?,?,?,?,?,?, 'new', ?, ?)",
            (display, norm, phon_key(norm), d.strategy, json.dumps(d.sources), json.dumps(d.parents),
             d.rationale, rnd, d.generator, d.direction, now))
        if cur.rowcount:
            added += 1
        else:
            dupes += 1
        if d.generator != "engine":
            # Isolated agents landing on the same name is a predictability signal: record every sighting.
            project.conn.execute(
                "INSERT OR IGNORE INTO sighting (candidate_id, generator) "
                "SELECT id, ? FROM candidate WHERE norm = ?", (d.generator, norm))
    project.conn.commit()
    stats = {"added": added, "duplicates": dupes, "empty": empty}
    project.log("candidates", **stats, strategies=_count(d.strategy for d in drafts))
    return stats


def _count(values) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return out
