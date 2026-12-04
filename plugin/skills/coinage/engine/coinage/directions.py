"""Directions and riffs: the user steers before volume.

A direction is a naming territory ("hand ledger", "payday calm") with a few sample names. The scout agent
proposes 6–8; the user picks 2–3 before any large generation, so a wrong brief costs minutes, not a round.

A riff is something the user offers: a root they like ("tally") or a whole name ("Tallywick"). Riffs become
candidates and seeds right away. In the first real run the winning name came from the user, not the engine.
"""

from __future__ import annotations

import json
import random
import zlib

from . import generate as gen
from . import rude
from .phonetics import normalize, syllabify
from .store import Project, utc_now

# Endings tried on user roots, beyond the general tail bank. Kept short and deliberate; slop signals still apply.
RIFF_ENDINGS = ["tron", "on", "o", "a", "er", "eer", "ery", "ette", "ix", "ly", "works", "wick", "ster", "ia", "ium",
                "ola", "ary", "ory", "kin", "let", "ling", "craft", "house", "box", "bot"]


def import_directions(project: Project, data: dict | list) -> dict[str, int]:
    """Store scout output. Each direction's samples also become candidates so they get measured."""
    items = data.get("directions", data) if isinstance(data, dict) else data
    now, rnd = utc_now(), project.round
    added = samples = 0
    drafts = []
    for d in items:
        label = d["label"].strip()
        cur = project.conn.execute(
            "INSERT OR IGNORE INTO direction (label, idea, samples_json, fit, risk, source, status, round, created_at)"
            " VALUES (?,?,?,?,?,?,'proposed',?,?)",
            (label, d.get("idea", ""), json.dumps(d.get("samples", [])), d.get("fit", ""), d.get("risk", ""),
             d.get("source", "scout"), rnd, now))
        added += cur.rowcount
        for s in d.get("samples", []):
            name = s["name"] if isinstance(s, dict) else s
            why = s.get("why", "") if isinstance(s, dict) else ""
            drafts.append(gen.Draft(name, "scout", [label], rationale=why, generator="agent:scout", direction=label))
            samples += 1
    project.conn.commit()
    stats = gen.add_candidates(project, drafts)
    project.log("directions", added=added, samples=samples, new_candidates=stats["added"])
    return {"directions": added, "samples": samples, "new_candidates": stats["added"]}


def list_directions(project: Project, status: str | None = None) -> list[dict]:
    sql = "SELECT * FROM direction" + (" WHERE status = ?" if status else "") + " ORDER BY id"
    rows = [dict(r) for r in project.rows(sql, (status,) if status else ())]
    for r in rows:
        r["samples"] = json.loads(r.pop("samples_json") or "[]")
    return rows


def _resolve(project: Project, token: str) -> int | None:
    token = token.strip()
    if token.isdigit():
        row = project.conn.execute("SELECT id FROM direction WHERE id = ?", (int(token),)).fetchone()
    else:
        row = project.conn.execute("SELECT id FROM direction WHERE lower(label) = lower(?)", (token,)).fetchone()
    return row["id"] if row else None


def pick(project: Project, tokens: list[str]) -> list[str]:
    """Mark these directions chosen and the rest dropped, then write the choice into the brief.

    Generators read the brief file, so the chosen directions travel with it."""
    ids = []
    for t in tokens:
        cid = _resolve(project, t)
        if cid is None:
            raise ValueError(f"no direction '{t}'; see 'directions show'")
        ids.append(cid)
    # Picking replaces the previous choice.
    project.conn.execute("UPDATE direction SET status = 'dropped' WHERE id NOT IN ({})"
                         .format(",".join("?" * len(ids))), ids)
    project.conn.executemany("UPDATE direction SET status = 'chosen' WHERE id = ?", [(i,) for i in ids])
    project.conn.commit()
    sync_brief(project)
    chosen = [d["label"] for d in list_directions(project, "chosen")]
    project.log("directions_pick", chosen=chosen)
    return chosen


def add_direction(project: Project, label: str, idea: str) -> None:
    """A direction the user names themselves. It is chosen immediately."""
    project.conn.execute(
        "INSERT INTO direction (label, idea, source, status, round, created_at) VALUES (?,?,'user','chosen',?,?) "
        "ON CONFLICT(label) DO UPDATE SET idea = excluded.idea, status = 'chosen'",
        (label.strip(), idea.strip(), project.round, utc_now()))
    project.conn.commit()
    sync_brief(project)


def sync_brief(project: Project) -> None:
    """Copy chosen directions and riffs into the brief under 'directions' and 'seeds'."""
    brief = project.brief()
    brief["directions"] = [{"label": d["label"], "idea": d["idea"],
                            "samples": [s["name"] if isinstance(s, dict) else s for s in d["samples"]]}
                           for d in list_directions(project, "chosen")]
    riffs = [dict(r) for r in project.rows("SELECT text, kind, note FROM riff ORDER BY id")]
    brief["seeds"] = {"roots": [r["text"] for r in riffs if r["kind"] == "root"],
                      "names": [r["text"] for r in riffs if r["kind"] == "name"],
                      "notes": [f"{r['text']}: {r['note']}" for r in riffs if r["note"]]}
    if not brief["directions"]:
        brief.pop("directions")
    if not riffs:
        brief.pop("seeds")
    project.set_brief(brief)


def riff_variants(root: str, project: Project, rng: random.Random, limit: int = 60) -> list[gen.Draft]:
    """Variations on a user root: root + endings, root + short lexicon words, syllable clips, light mutations."""
    r = normalize(root)
    if len(r) < 3:
        return []
    tails = [t["text"] for t in project.rows("SELECT DISTINCT text FROM fragment WHERE position IN ('tail','any') "
                                             "AND length(text) <= 5")]
    words = [normalize(w["word"]) for w in project.rows("SELECT word FROM lexicon")
             if " " not in w["word"] and 3 <= len(normalize(w["word"])) <= 6]
    names: list[tuple[str, str]] = []
    for ending in RIFF_ENDINGS + rng.sample(tails, min(len(tails), 20)):
        names.append((gen.smooth_join(r, ending, rng), f"{root} + -{ending}"))
    for w in rng.sample(words, min(len(words), 15)):
        names.append((r + w, f"{root} + {w}"))
        names.append((w + r, f"{w} + {root}"))
    sylls = syllabify(r)
    if len(sylls) >= 2:
        names.append((sylls[0] + "o", f"clip of {root}"))
    for _ in range(8):
        names.append((gen.mutate_name(r, rng), f"variant of {root}"))
    seen, out = {r}, []
    for name, why in names:
        if name and name not in seen:
            seen.add(name)
            # generator "riff", not "engine": few and deliberate, so they skip triage and all reach the slop judge.
            out.append(gen.Draft(name, "riff", [root], rationale=why, generator="riff"))
    return out[:limit]


def _rude_warning(norm: str) -> str:
    block, warning = rude.assess(norm)
    return f"rude word: {block}" if block else warning


def add_riffs(project: Project, items: list[str], kind: str, note: str = "") -> dict[str, int]:
    """Store user riffs. Names become candidates (shortlisted); roots spawn variants for triage."""
    now, rnd = utc_now(), project.round
    rng = random.Random(zlib.crc32(f"{project.slug}:riff:{rnd}:{','.join(items)}".encode()))
    drafts: list[gen.Draft] = []
    for text in items:
        project.conn.execute(
            "INSERT INTO riff (text, kind, note, round, created_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(text) DO UPDATE SET note = CASE WHEN excluded.note != '' THEN excluded.note ELSE note END",
            (text.strip(), kind, note, rnd, now))
        if kind == "name":
            drafts.append(gen.Draft(text.strip(), "user", [text], rationale=note or "offered by the user",
                                    generator="user"))
        else:
            drafts.extend(riff_variants(text, project, rng))
    project.conn.commit()
    stats = gen.add_candidates(project, drafts)
    if kind == "name":
        norms = [normalize(t) for t in items]
        project.conn.execute(
            f"UPDATE candidate SET status = 'shortlisted' WHERE norm IN ({','.join('?' * len(norms))}) "
            "AND status NOT IN ('favorite', 'rejected')", norms)
        # The user's own name skips the filter, so record any rude-word hit as a warning they and the critic see.
        project.conn.executemany("UPDATE candidate SET warnings = ? WHERE norm = ?",
                                 [(_rude_warning(n), n) for n in norms])
        project.conn.commit()
    sync_brief(project)
    project.log("riff", kind=kind, items=items, new_candidates=stats["added"])
    return {"riffs": len(items), "new_candidates": stats["added"]}
