"""User feedback and evolutionary rounds."""

from __future__ import annotations

import json
import random
import re
import zlib

from . import generate as gen
from . import rank
from .morphology import extract_fragments
from .phonetics import normalize
from .store import Project, utc_now

ACTIONS = {"favorite": "favorite", "fav": "favorite", "star": "favorite", "shortlist": "shortlist",
           "keep": "shortlist", "reject": "reject", "no": "reject", "note": "note", "clear": "clear"}
STATUS_FOR = {"favorite": "favorite", "shortlist": "shortlisted", "reject": "rejected", "clear": "scored",
              "note": None}
REASONS = ("generic", "too_corporate", "too_playful", "too_literal", "too_abstract", "too_artificial",
           "hard_to_say", "wrong_associations", "too_similar", "dislike")


def _resolve(project: Project, token: str) -> int | None:
    token = token.strip().lstrip("#")
    if token.isdigit():
        row = project.conn.execute("SELECT id FROM candidate WHERE id = ?", (int(token),)).fetchone()
    else:
        row = project.conn.execute("SELECT id FROM candidate WHERE norm = ?", (normalize(token),)).fetchone()
    return row["id"] if row else None


def parse_feedback(text: str) -> list[tuple[str, list[str], str, str]]:
    """Parse one instruction per line. Returns (action, targets, reason, note).

    Format: <action> <ids or names...> [reason] [: free note]
      favorite 12 15
      reject 45 Gravelbox too_literal: sounds like landscaping
      note 12: love the sound
    """
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("coinage-feedback"):
            continue
        head, _, note = line.partition(":")
        parts = head.split()
        action = ACTIONS.get(parts[0].lower())
        if action is None:
            raise ValueError(f"unknown action '{parts[0]}' in: {line}")
        targets, reason = [], ""
        for tok in parts[1:]:
            if tok.lower() in REASONS:
                reason = tok.lower()
            else:
                targets.append(tok)
        out.append((action, targets, reason, note.strip()))
    return out


def apply_feedback(project: Project, text: str) -> dict[str, int]:
    """Store feedback, update statuses and nudge fragment weights toward what the user likes."""
    counts: dict[str, int] = {"unknown": 0}
    now, rnd = utc_now(), project.round
    unknown = []
    for action, targets, reason, note in parse_feedback(text):
        for token in targets:
            cid = _resolve(project, token)
            if cid is None:
                counts["unknown"] += 1
                unknown.append(token)
                continue
            project.conn.execute(
                "INSERT INTO feedback (candidate_id, action, reason, note, round, created_at) VALUES (?,?,?,?,?,?)",
                (cid, action, reason, note, rnd, now))
            status = STATUS_FOR[action]
            if status:
                project.conn.execute("UPDATE candidate SET status = ? WHERE id = ?", (status, cid))
            _nudge_fragments(project, cid, liked=status in ("favorite", "shortlisted"),
                             disliked=status == "rejected")
            counts[action] = counts.get(action, 0) + 1
    project.conn.commit()
    project.log("feedback", **counts, unknown_tokens=unknown)
    return counts


def _nudge_fragments(project: Project, cid: int, liked: bool, disliked: bool) -> None:
    norm = project.conn.execute("SELECT norm FROM candidate WHERE id = ?", (cid,)).fetchone()["norm"]
    if liked:
        for text, pos in extract_fragments(norm):
            project.conn.execute(
                "INSERT INTO fragment (text, position, impressions, source, weight) VALUES (?,?,?,?,1.6) "
                "ON CONFLICT(text, position) DO UPDATE SET weight = weight + 0.5", (text, pos, "liked", "feedback"))
    if disliked:
        for text, _ in extract_fragments(norm):
            project.conn.execute("UPDATE fragment SET weight = MAX(0.1, weight * 0.7) WHERE text = ?", (text,))


def seeds(project: Project) -> list[dict]:
    """Favorites and shortlist; falls back to the current top 10 when the user has not picked any."""
    rows = [dict(r) for r in project.rows(
        "SELECT id, name, norm, sources_json FROM candidate WHERE status IN ('favorite', 'shortlisted')")]
    if rows:
        return rows
    return [{"id": r["id"], "name": r["name"], "norm": r["norm"], "sources_json": json.dumps(r["sources"])}
            for r in rank.leaderboard(project, limit=10)]


def evolve(project: Project, n: int) -> tuple[list[gen.Draft], dict]:
    """Start a new round: mutations and recombinations of seeds, plus a protected share of fresh exploration."""
    seed_rows = seeds(project)
    rnd = project.next_round()
    rng = random.Random(zlib.crc32(f"{project.slug}:evolve:{rnd}".encode()))
    explore = int(n * project.config().get("explore_share", 0.25))
    exploit = n - explore
    drafts: list[gen.Draft] = []
    if seed_rows:
        seed_tuples = [(s["norm"], [s["id"]], json.loads(s["sources_json"] or "[]")) for s in seed_rows]
        drafts += gen.mutation(seed_tuples, int(exploit * 0.45), rng)
        tails = [f["text"] for f in project.rows("SELECT text FROM fragment WHERE position IN ('tail','any')")]
        heads = [f["text"] for f in project.rows("SELECT text FROM fragment WHERE position IN ('head','any')")]
        for _ in range(int(exploit * 0.3)):
            s = rng.choice(seed_rows)
            pieces = extract_fragments(s["norm"])
            seed_heads = [t for t, p in pieces if p in ("head", "any")] or [s["norm"][:4]]
            seed_tails = [t for t, p in pieces if p in ("tail", "any")] or [s["norm"][-3:]]
            if rng.random() < 0.5 and tails:
                name = gen.smooth_join(rng.choice(seed_heads), rng.choice(tails), rng)
            elif heads:
                name = gen.smooth_join(rng.choice(heads), rng.choice(seed_tails), rng)
            else:
                continue
            drafts.append(gen.Draft(name, "evolution", [s["name"]], [s["id"]]))
        words = [r["word"] for r in project.rows("SELECT word FROM lexicon")]
        for _ in range(int(exploit * 0.25)):
            s = rng.choice(seed_rows)
            if words and (name := gen.blend(s["norm"], rng.choice(words)) if rng.random() < 0.5
                          else gen.blend(rng.choice(words), s["norm"])):
                drafts.append(gen.Draft(name, "evolution", [s["name"]], [s["id"]]))
    drafts += gen.generate(project, explore, lexicon_filter=lambda w: (w["distance"] or 0) >= 2)
    stats = {"round": rnd, "seeds": len(seed_rows), "exploit": len(drafts) - explore, "explore": explore}
    project.log("evolve", **stats)
    return drafts, stats
