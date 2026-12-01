"""English-centric sound heuristics: normalisation, syllables, phonetic keys, pronounceability and spellability.

These are cheap screens, not linguistic truth. They catch obvious problems before any AI sees a name.
"""

from __future__ import annotations

import re
import unicodedata

VOWELS = set("aeiouy")

# Consonant clusters English speakers accept at the start of a syllable.
ONSETS = {
    "bl", "br", "ch", "cl", "cr", "dr", "dw", "fl", "fr", "gl", "gr", "gw", "kl", "kr", "kw", "ph", "pl", "pr",
    "qu", "sc", "sh", "sk", "sl", "sm", "sn", "sp", "st", "sw", "th", "tr", "tw", "wh", "wr", "scr", "shr", "spl",
    "spr", "squ", "str", "thr", "sch", "chr", "phr", "gn", "kn", "ps", "gh",
}
# Clusters that are fine at the end of a syllable or word.
CODAS = {
    "ck", "ct", "ft", "ght", "ld", "lf", "lk", "lm", "lp", "lt", "mb", "mp", "nd", "ng", "nk", "nt", "pt", "rb",
    "rc", "rd", "rf", "rg", "rk", "rl", "rm", "rn", "rp", "rs", "rt", "rth", "sk", "sp", "st", "th", "sh", "ch",
    "tch", "dge", "nch", "nth", "rch", "rst", "nst", "lth", "xt", "ngs", "nks", "nts", "rds", "rks", "lds", "lts",
    "ss", "ll", "ff", "zz", "ns", "ms", "ls", "ts", "ks", "ps", "ds", "gs", "bs", "x", "rld", "rve", "ve",
}
DIGRAPHS = ("ch", "sh", "th", "ph", "wh", "ck", "ng", "qu", "gh")


def normalize(name: str) -> str:
    """Lowercase ASCII letters only: accents stripped, spaces and punctuation removed."""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z]", "", text.lower())


def _is_vowel(word: str, i: int) -> bool:
    ch = word[i]
    if ch in "aeiou":
        return True
    if ch == "y":
        # y is a consonant before a vowel at the start of a syllable ("yard", "beyond").
        nxt = word[i + 1] if i + 1 < len(word) else ""
        return not (nxt in "aeiou" and (i == 0 or word[i - 1] in "aeiou"))
    return False


def syllabify(word: str) -> list[str]:
    """Split a word into syllables with a maximal-onset heuristic."""
    w = normalize(word)
    if not w:
        return []
    flags = [_is_vowel(w, i) for i in range(len(w))]
    # Silent final e after a consonant ("forge", "cue" stays): drop its vowel status unless it is "-le".
    if len(w) > 2 and w.endswith("e") and not flags[-2] and not w.endswith("le") and any(flags[:-2]):
        flags[-1] = False
    nuclei: list[tuple[int, int]] = []
    i = 0
    while i < len(w):
        if flags[i]:
            j = i
            while j + 1 < len(w) and flags[j + 1]:
                j += 1
            nuclei.append((i, j))
            i = j + 1
        else:
            i += 1
    if len(nuclei) <= 1:
        return [w]
    cuts = []
    for (_, end), (start, _) in zip(nuclei, nuclei[1:]):
        cluster = w[end + 1:start]
        split = end + 1
        if len(cluster) == 1:
            split = end + 1  # V-CV
        elif cluster:
            # Largest legal onset goes to the next syllable.
            for k in range(len(cluster)):
                tail = cluster[k:]
                if tail in ONSETS or len(tail) == 1:
                    split = end + 1 + k
                    break
        cuts.append(split)
    parts, prev = [], 0
    for cut in cuts:
        parts.append(w[prev:cut])
        prev = cut
    parts.append(w[prev:])
    return [p for p in parts if p]


def syllable_count(word: str) -> int:
    """Number of syllables by the heuristic above (minimum 1 for non-empty words)."""
    return len(syllabify(word)) if normalize(word) else 0


_SOUND_RULES = [
    (r"ch", "C"), (r"sh", "S"), (r"th", "T"), (r"ph", "f"), (r"ck", "k"), (r"gh(?=[^aeiouy]|$)", ""), (r"qu", "kw"), (r"q", "k"), (r"x", "ks"),
    (r"c(?=[eiy])", "s"), (r"c", "k"), (r"z", "s"), (r"dg", "j"), (r"wh", "w"), (r"kn", "n"), (r"wr", "r"),
    (r"(?<=[a-z])e$", ""), (r"y", "i"),
]


def sound_spelling(word: str) -> str:
    """Rough sound-based respelling: 'Lumyx' and 'Lumix' map to the same string."""
    w = normalize(word)
    for pattern, repl in _SOUND_RULES:
        w = re.sub(pattern, repl, w)
    return re.sub(r"(.)\1+", r"\1", w)


def phon_key(word: str) -> str:
    """Phonetic family key: sound spelling with every vowel group reduced to 'a'."""
    return re.sub(r"[aeiou]+", "a", sound_spelling(word)) or normalize(word)


def levenshtein(a: str, b: str) -> int:
    """Edit distance between two strings."""
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def similarity(a: str, b: str) -> float:
    """0..1 similarity, the better of spelling and sound comparisons."""
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    spell = 1 - levenshtein(na, nb) / max(len(na), len(nb))
    sa, sb = sound_spelling(na), sound_spelling(nb)
    sound = 1 - levenshtein(sa, sb) / max(len(sa), len(sb), 1)
    return max(spell, sound)


def _clusters(word: str) -> list[tuple[int, str]]:
    """Runs of consonants with their start index."""
    w = normalize(word)
    out, i = [], 0
    while i < len(w):
        if not _is_vowel(w, i):
            j = i
            while j + 1 < len(w) and not _is_vowel(w, j + 1):
                j += 1
            out.append((i, w[i:j + 1]))
            i = j + 1
        else:
            i += 1
    return out


def _cluster_ok(cluster: str, at_start: bool, at_end: bool) -> bool:
    if len(cluster) == 1:
        return True
    if at_start:
        return cluster in ONSETS
    if at_end:
        return cluster in CODAS or cluster[-1] == "s" and cluster[:-1] in CODAS
    # Medial: any coda + onset split works ("ndr" = nd|r or n|dr).
    for k in range(len(cluster) + 1):
        left, right = cluster[:k], cluster[k:]
        left_ok = len(left) <= 1 or left in CODAS
        right_ok = len(right) <= 1 or right in ONSETS
        if left_ok and right_ok:
            return True
    return False


def pronounceability(word: str) -> tuple[float, list[str]]:
    """0..1 ease-of-saying score with reasons for each penalty."""
    w = normalize(word)
    if not w:
        return 0.0, ["empty"]
    score, reasons = 1.0, []
    if not any(_is_vowel(w, i) for i in range(len(w))):
        return 0.0, ["no vowels"]
    for start, cluster in _clusters(w):
        at_start, at_end = start == 0, start + len(cluster) == len(w)
        if not _cluster_ok(cluster, at_start, at_end):
            score -= 0.5 if len(cluster) > 3 else 0.35 if len(cluster) > 2 else 0.2
            reasons.append(f"cluster '{cluster}'")
    if re.search(r"[aeiou]{3,}", w):
        score -= 0.25
        reasons.append("three vowels in a row")
    if re.search(r"(.)\1\1", w):
        score -= 0.4
        reasons.append("triple letter")
    if re.search(r"q(?!u)", w):
        score -= 0.2
        reasons.append("q without u")
    if re.search(r"[jvq]$", w):
        score -= 0.15
        reasons.append("hard final letter")
    return max(0.0, round(score, 2)), reasons


def spellability(word: str) -> tuple[float, list[str]]:
    """0..1 estimate of how easily someone writes the name after only hearing it."""
    w = normalize(word)
    score, reasons = 1.0, []
    checks = [
        (r"ph", 0.15, "ph or f?"), (r"y(?=[^aeiou]|$)", 0.1, "y or i?"), (r"(?<!s)c(?=[aou])|k", 0.05, "c or k?"),
        (r"([b-df-hj-np-tv-z])\1", 0.1, "double letter"), (r"x", 0.05, "x or ks?"), (r"z", 0.05, "z or s?"),
        (r"[^aeiou]e$", 0.05, "silent e"), (r"ou|au|ei|ie", 0.1, "vowel pair"), (r"gh|kn|wr|mb$", 0.15, "silent letter"),
    ]
    for pattern, cost, reason in checks:
        if re.search(pattern, w):
            score -= cost
            reasons.append(reason)
    if len(w) > 10:
        score -= 0.1
        reasons.append("long")
    return max(0.0, round(score, 2)), reasons
