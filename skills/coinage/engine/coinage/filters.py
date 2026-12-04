"""Deterministic filtering: structure, blocklist, rude words, pronounceability, prior rejects, baseline and
phonetic families.

Status flow for a new candidate:
  new -> filtered (hard fail, reason kept) | slop (code slop over cutoff) | variant (same family as a leader) | ready
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import rude, slop
from .phonetics import normalize, pronounceability, spellability, syllable_count
from .store import Project, add_scores

DATA = Path(__file__).parent / "data"
CODE_SLOP_CUTOFF = 70
MIN_PRONOUNCEABILITY = 0.6


def _blocklist(project: Project) -> list[str]:
    base = json.loads((DATA / "blocklist.json").read_text(encoding="utf-8"))["substrings"]
    return base + [b.lower() for b in project.config().get("banned", [])]


def _blocked(norm: str, patterns: list[str]) -> str | None:
    for p in patterns:
        if p.startswith("re:"):
            if re.search(p[3:], norm):
                return p
        elif p.startswith("^"):
            if norm.startswith(p[1:]):
                return p
        elif p in norm:
            return p
    return None


def structure_failure(display: str, norm: str, rules: dict) -> str | None:
    """Reason the name breaks a hard structural rule, or None."""
    if len(norm) < rules.get("min_len", 1):
        return f"shorter than {rules['min_len']}"
    if len(norm) > rules.get("max_len", 99):
        return f"longer than {rules['max_len']}"
    if syllable_count(norm) > rules.get("max_syllables", 99):
        return f"more than {rules['max_syllables']} syllables"
    if len(display.split()) > rules.get("max_words", 99):
        return f"more than {rules['max_words']} word(s)"
    if rules.get("ascii_only") and not display.replace(" ", "").replace("-", "").isascii():
        return "non-ASCII"
    return None


def literal_terms(project: Project) -> list[str]:
    """Category words from the brief that make a name too literal."""
    brief = project.brief()
    terms = brief.get("literal_terms") or []
    return [t for t in terms if isinstance(t, str)]


def baseline_names(project: Project) -> list[str]:
    return [r["norm"] for r in project.rows("SELECT norm FROM baseline")]


def convergence_counts(project: Project) -> dict[int, int]:
    """How many isolated generators produced each candidate."""
    return {r["candidate_id"]: r["n"] for r in project.rows(
        "SELECT candidate_id, COUNT(*) AS n FROM sighting GROUP BY candidate_id")}


def code_slop_scorer(project: Project):
    """A function norm, cid -> (points, reasons) bound to the project's current brief, baseline and lexicon."""
    config = project.config()
    terms, baseline = literal_terms(project), baseline_names(project)
    project_overused = config.get("project_overused", {})
    lexicon = [normalize(r["word"]) for r in project.rows("SELECT word FROM lexicon")]
    converged = convergence_counts(project)

    def score(norm: str, cid: int) -> tuple[int, list[str]]:
        return slop.code_signals(norm, terms, baseline, project_overused, lexicon, converged.get(cid, 0))

    return score


def rescore_code(project: Project) -> int:
    """Recompute code slop signals for every live candidate, e.g. after the brief or baseline changed."""
    score = code_slop_scorer(project)
    rows = project.rows("SELECT id, norm FROM candidate WHERE status NOT IN ('new', 'filtered')")
    add_scores(project, "slop", [(r["id"], "code", score(r["norm"], r["id"])[0]) for r in rows], model="code")
    return len(rows)


def run(project: Project) -> dict[str, int]:
    """Filter every 'new' candidate. Returns counts per outcome."""
    config = project.config()
    rules, cutoff = config["structure"], config.get("slop_code_cutoff", CODE_SLOP_CUTOFF)
    blocklist = _blocklist(project)
    code_slop = code_slop_scorer(project)
    rejected_keys = {r["phon_key"] for r in project.rows(
        "SELECT c.phon_key FROM feedback f JOIN candidate c ON c.id = f.candidate_id WHERE f.action = 'reject'")}
    leaders = {r["phon_key"]: r["id"] for r in project.rows(
        "SELECT phon_key, MIN(id) AS id FROM candidate WHERE status NOT IN ('new', 'filtered') GROUP BY phon_key")}

    counts = {"filtered": 0, "slop": 0, "variant": 0, "ready": 0}
    code_scores = []
    rows = project.rows("SELECT id, name, norm, phon_key FROM candidate WHERE status = 'new' ORDER BY id")
    # Easier names lead their family.
    rows.sort(key=lambda r: (-pronounceability(r["norm"])[0] - spellability(r["norm"])[0], len(r["norm"]), r["id"]))
    for row in rows:
        cid, norm, key = row["id"], row["norm"], row["phon_key"]
        status, reason = "ready", ""
        rude_block, warning = rude.assess(norm)
        if (why := structure_failure(row["name"], norm, rules)):
            status, reason = "filtered", why
        elif (word := _blocked(norm, blocklist)):
            status, reason = "filtered", f"blocked '{word.lstrip('^')}'"
        elif rude_block:
            status, reason = "filtered", rude_block
        elif (pron := pronounceability(norm))[0] < MIN_PRONOUNCEABILITY:
            status, reason = "filtered", "hard to say: " + "; ".join(pron[1])
        elif key in rejected_keys:
            status, reason = "filtered", "sounds like a rejected name"
        else:
            points, why_slop = code_slop(norm, cid)
            code_scores.append((cid, "code", points))
            if points >= cutoff:
                status, reason = "slop", "; ".join(why_slop)
            elif key in leaders:
                status, reason = "variant", f"family of #{leaders[key]}"
            else:
                leaders[key] = cid
        project.conn.execute(
            "UPDATE candidate SET status = ?, filter_reason = ?, family_id = ?, warnings = ? WHERE id = ?",
            (status, reason, leaders.get(key), warning, cid))
        counts[status] += 1
    project.conn.commit()
    add_scores(project, "slop", code_scores, model="code")
    project.log("filter", **counts)
    return counts


def normalize_name(name: str) -> str:
    """Public alias used by the CLI."""
    return normalize(name)
