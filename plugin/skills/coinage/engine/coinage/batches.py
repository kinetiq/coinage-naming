"""Batch files exchanged with subagents. Code picks and blinds the items; agents return JSON; code imports it.

Every batch file holds only what its stage may see. The scorer never sees strategy, rationale or effort.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

from . import rank
from .phonetics import pronounceability, spellability
from .slop import final_slop
from .store import SECOND_OPINION_PREFIX, Project, add_scores, latest_scores, slop_scores, utc_now

STAGES = ("triage", "slop", "score", "screen", "research", "critic")
TRIAGE_KEEP_SHARE = 0.12
# Share of each second-opinion batch filled with clear passes and clear slop. A batch of only borderline names makes
# the judge grade on a curve and spread them apart.
ANCHOR_SHARE = 0.25
CRITERIA = tuple(rank.DEFAULT_WEIGHTS)
RISKS = ("none", "low", "medium", "high", "unknown")

RUBRIC = {
    "memorability": "Recalled after one hearing or sighting.",
    "phonetic": "Pleasant and easy to say aloud for the audience.",
    "distinctiveness": "Stands apart from competitors and from typical names in this category.",
    "resonance": "Meaning or sound connects to what the product does or makes people feel.",
    "spellability": "Passes the phone test: someone who hears it once on a call can spell it, and it can't be misheard "
                    "as another word (Lattice is heard as 'lettuce').",
    "extensibility": "Still works if the product grows into adjacent features or a company name, and isn't so narrow "
                     "it has to be replaced later (ZenPayroll became Gusto).",
    "emotion": "Creates the feeling the brief asks for.",
    "timelessness": "Will not sound dated in 10-20 years: no naming trends of the moment (-ly, -ify, dropped vowels "
                    "like Flickr, AI-everything).",
    "visual": "Looks good as a word: balance, letter heights, symmetry, a logo-ready form.",
}


def brief_summary(project: Project) -> dict:
    """The brief fields every judging agent receives."""
    b = project.brief()
    keep = ("positioning", "bar_test", "product", "audience", "personality", "impressions", "name_types", "desired",
            "undesired", "competitors", "references_liked", "references_disliked", "languages", "notes")
    return {k: b[k] for k in keep if b.get(k)}


def taste_summary(project: Project) -> dict:
    """User feedback so far, as counts and examples, for scorer and critic context."""
    rows = project.rows(
        "SELECT c.name, f.action, f.reason, f.note FROM feedback f JOIN candidate c ON c.id = f.candidate_id "
        "WHERE f.id IN (SELECT MAX(id) FROM feedback WHERE action != 'note' GROUP BY candidate_id)")
    notes = project.rows(
        "SELECT c.name, f.note FROM feedback f JOIN candidate c ON c.id = f.candidate_id WHERE f.note != ''")
    if not rows and not notes:
        return {}
    reasons: dict[str, int] = {}
    for r in rows:
        if r["action"] == "reject" and r["reason"]:
            reasons[r["reason"]] = reasons.get(r["reason"], 0) + 1
    return {
        "liked": [r["name"] for r in rows if r["action"] in ("favorite", "shortlist")][:20],
        "rejected": [r["name"] for r in rows if r["action"] == "reject"][:20],
        "reject_reasons": reasons,
        "notes": [f"{r['name']}: {r['note']}" for r in notes][-15:],
    }


def _stratified(rows: list[dict], limit: int, key) -> list[dict]:
    """Best rows by key, taken round-robin across strategies so no single strategy fills the budget."""
    by_strategy: dict[str, list[dict]] = {}
    for r in sorted(rows, key=key, reverse=True):
        by_strategy.setdefault(r["strategy"], []).append(r)
    picked: list[dict] = []
    while len(picked) < limit and any(by_strategy.values()):
        for bucket in by_strategy.values():
            if bucket and len(picked) < limit:
                picked.append(bucket.pop(0))
    return picked


def in_flight(project: Project, stage: str) -> set[int]:
    """Candidate ids already sitting in this stage's unanswered batch files."""
    ids: set[int] = set()
    for path in pending(project):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["stage"] == stage:
            ids |= {item["id"] for item in data["items"]}
    return ids


def select(project: Project, stage: str, limit: int | None = None, rejudge: bool = False) -> list[dict]:
    """Candidates due for a stage, within the stage budget, skipping ones already exported.

    rejudge (slop only): send this round's agent-made names back to the judge, whatever their verdict was,
    e.g. after the judge's instructions or the brief changed."""
    busy = in_flight(project, stage)
    budget = project.config()["budget"]
    if stage == "slop" and rejudge:
        return [dict(r) for r in project.rows(
            "SELECT id, name, norm, strategy, generator FROM candidate WHERE round = ? AND generator != 'engine' "
            "AND status IN ('judged', 'scored', 'slop')", (project.round,)) if r["id"] not in busy][: limit or None]
    if stage == "slop":
        rows = [dict(r) for r in project.rows(
            "SELECT id, name, norm, strategy, generator FROM candidate WHERE status = 'ready'") if r["id"] not in busy]
        code = latest_scores(project, "slop")

        def priority(r: dict) -> float:
            ease = pronounceability(r["norm"])[0] + spellability(r["norm"])[0]
            return ease - code.get(r["id"], {}).get("code", 0) / 50

        # Agent-made names are few and deliberate: all of them get judged. Code names fill the rest of the budget,
        # and once triage has run, only the code names triage kept are eligible.
        cap = limit or budget["slop_gate"]
        # Names the user picked or coined still get blind measures, so they compare fairly with the rest.
        judged = latest_scores(project, "slop")
        picked = [dict(r) for r in project.rows(
            "SELECT id, name, norm, strategy, generator FROM candidate WHERE status IN ('favorite', 'shortlisted')")
            if r["id"] not in busy and "judge" not in judged.get(r["id"], {})]
        rows = picked + rows
        agent_rows = [r for r in rows if r["generator"] != "engine"][:cap]
        code_rows = [r for r in rows if r["generator"] == "engine"]
        triage = latest_scores(project, "triage")
        if triage:
            code_rows = [r for r in code_rows if triage.get(r["id"], {}).get("keep") == 1]
        return agent_rows + _stratified(code_rows, cap - len(agent_rows), priority)
    if stage == "triage":
        done = latest_scores(project, "triage")
        rows = [dict(r) for r in project.rows(
            "SELECT id, name, norm, strategy, round FROM candidate WHERE status = 'ready' AND generator = 'engine'")
            if r["id"] not in busy and r["id"] not in done]
        current = project.round
        # This round's names first: they reflect the latest brief and feedback.
        return _stratified(rows, limit or budget.get("triage", 3000),
                           lambda r: (r["round"] == current) * 10 + pronounceability(r["norm"])[0])
    if stage == "score":
        creative = latest_scores(project, "creative")
        rows = [dict(r) for r in project.rows(
            "SELECT id, name, norm, strategy, status FROM candidate WHERE status IN ('judged', 'favorite', 'shortlisted')")
            if r["id"] not in busy and (r["status"] == "judged" or r["id"] not in creative)]
        slop = slop_scores(project)
        rows.sort(key=lambda r: _final(slop, r["id"]))
        return rows[: limit or budget["score"]]
    if stage in ("critic", "research"):
        board = [r for r in rank.leaderboard(project, current_round=True) if r["id"] not in busy]
        if stage == "research":
            # Full research is the costliest per name: only names the screen did not already rule out, and (unless
            # domains are ignored) only names with a workable domain.
            ignore_domains = project.config()["domains"].get("mode") == "ignore"
            done = _with_depth(project, "full")
            board = [r for r in board if r["id"] not in done and r["collision"] != "high"
                     and (ignore_domains or r["availability"] != 0)]
        else:
            board = [r for r in board if not r["critique"]]
        return board[: limit or budget[stage]]
    if stage == "screen":
        # The fast agent screen follows the free code screen ('screen' command) and skips names it already sank.
        quick, screened = _with_depth(project, "quick"), _with_depth(project, "screen")
        board = [r for r in rank.leaderboard(project, current_round=True)
                 if r["id"] in quick and r["id"] not in screened and r["id"] not in busy and r["collision"] != "high"]
        for r in board:
            r["quick"] = [dict(x) for x in project.rows(
                "SELECT kind, finding, risk FROM research WHERE candidate_id = ? AND depth = 'quick'", (r["id"],))]
        return board[: limit or budget.get("screen", 40)]
    raise ValueError(f"unknown stage {stage}")


def _final(scores: dict[int, dict[str, float]], cid: int) -> int:
    s = scores.get(cid, {})
    return final_slop(s.get("judge"), s.get("code", 0))


def second_opinion_queue(project: Project) -> list[dict]:
    """Judged names with one judge opinion whose final slop lands in the borderline band (config slop_band).

    One judge is noisy near the cutoff: the same name can get a 5 from one judge and a 7 from the next. These names
    get a second, isolated opinion, and the gate then uses the mean of the two."""
    lo, hi = project.config()["slop_band"]
    busy = in_flight(project, "slop")
    scores = slop_scores(project)
    return [dict(r) for r in project.rows(
        "SELECT id, name, norm, strategy, generator, round FROM candidate WHERE status IN ('judged', 'scored', 'slop')")
        if r["id"] not in busy and scores.get(r["id"], {}).get("opinions") == 1
        and lo <= _final(scores, r["id"]) <= hi]


def _anchors(project: Project, exclude: set[int], rng: random.Random) -> tuple[list[dict], list[dict]]:
    """Clear passes and clear slop (outside the band) to mix into second-opinion batches.

    Names with one opinion and from this round come first, in random order within each group."""
    lo, hi = project.config()["slop_band"]
    scores = slop_scores(project)
    rows = [dict(r) for r in project.rows(
        "SELECT id, name, norm, strategy, generator, round FROM candidate WHERE status IN ('judged', 'scored', 'slop')")
        if r["id"] not in exclude and "judge" in scores.get(r["id"], {})]
    rng.shuffle(rows)
    rows.sort(key=lambda r: (scores[r["id"]]["opinions"], r["round"] != project.round))
    return ([r for r in rows if _final(scores, r["id"]) < lo], [r for r in rows if _final(scores, r["id"]) > hi])


def _second_opinion_chunks(project: Project, size: int, limit: int | None) -> list[list[dict]]:
    """Split the second-opinion queue into batches, each topped up with clear passes and clear slop."""
    queue = second_opinion_queue(project)[: limit or None]
    if not queue:
        return []
    rng = random.Random(utc_now())
    rng.shuffle(queue)
    passes, slops = _anchors(project, {r["id"] for r in queue} | in_flight(project, "slop"), rng)
    core = max(1, size - int(size * ANCHOR_SHARE))
    chunks = []
    for start in range(0, len(queue), core):
        chunk = queue[start:start + core]
        wanted = max(2, round(len(chunk) * ANCHOR_SHARE / (1 - ANCHOR_SHARE)))
        # Half clear passes, half clear slop; if one side runs short, the other fills in.
        n_slop = min(len(slops), wanted // 2)
        n_pass = min(len(passes), wanted - n_slop)
        n_slop = min(len(slops), wanted - n_pass)
        chunk = chunk + passes[:n_pass] + slops[:n_slop]
        passes, slops = passes[n_pass:], slops[n_slop:]
        rng.shuffle(chunk)
        chunks.append(chunk)
    return chunks


def _with_depth(project: Project, depth: str) -> set[int]:
    return {r["candidate_id"] for r in project.rows(
        "SELECT DISTINCT candidate_id FROM research WHERE depth = ?", (depth,))}


def _item(stage: str, row: dict) -> dict:
    if stage in ("slop", "score", "triage"):
        return {"id": row["id"], "name": row["name"]}
    if stage == "screen":
        return {"id": row["id"], "name": row["name"], "already_found": row["quick"]}
    item = {"id": row["id"], "name": row["name"], "creative": row["creative"], "slop": row["slop"],
            "criteria": row["criteria"], "domains": [{k: d[k] for k in ("domain", "status", "confidence")}
                                                     for d in row["domains"]]}
    if stage == "critic":
        item.update(rationale=row["rationale"], sources=row["sources"], slop_flags=row["slop_flags"],
                    warnings=row["warnings"],
                    research=row.get("research", []))
    return item


def export(project: Project, stage: str, size: int = 0, limit: int | None = None,
           rejudge: bool = False, second: bool = False) -> list[Path]:
    """Write batch files for a stage. Returns their paths.

    second (slop only): export the second-opinion queue instead of new names, mixed with clear passes and clear slop.
    These batches look like any other slop batch to the judge. Their id prefix (slop2-) tells the import to add the
    score to the name's judge scores instead of replacing them."""
    if second and stage != "slop":
        raise ValueError("second opinions are for the slop stage only")
    size = size or {"triage": 300, "slop": 80, "score": 50, "screen": 10, "critic": 15, "research": 4}[stage]
    if second:
        chunks = _second_opinion_chunks(project, size, limit)
        rows = [r for c in chunks for r in c]
    else:
        rows = select(project, stage, limit, rejudge=rejudge)
        rng = random.Random(utc_now())
        rng.shuffle(rows)
        chunks = [rows[start:start + size] for start in range(0, len(rows), size)]
    header = {"stage": stage, "brief": brief_summary(project), "round": project.round}
    if stage == "triage":
        header.update(keep_max=max(3, int(size * TRIAGE_KEEP_SHARE)))
    if stage == "score":
        header.update(rubric=RUBRIC, scale="0-10 integers; 5 = typical for the category; 9-10 rare",
                      taste=taste_summary(project))
    if stage == "slop":
        header.update(taste=taste_summary(project))
    if stage == "critic":
        header.update(taste=taste_summary(project))
        for row in rows:
            row["research"] = [dict(r) for r in project.rows(
                "SELECT kind, finding, risk, source_url, verified FROM research WHERE candidate_id = ?", (row["id"],))]
    paths = []
    prefix = SECOND_OPINION_PREFIX if second else f"{stage}-"
    existing = [p for p in project.batches.glob(f"{prefix}r{project.round}-*.json")
                if not p.name.endswith(".out.json")]
    for n, chunk in enumerate(chunks, start=1 + len(existing)):
        batch_id = f"{prefix}r{project.round}-{n:03d}"
        items = [_item(stage, r) for r in chunk]
        payload = {**header, "batch": batch_id, "items": items,
                   "write_results_to": str(project.batches / f"{batch_id}.out.json")}
        path = project.batches / f"{batch_id}.json"
        path.write_text(json.dumps(payload, indent=1), encoding="utf-8")
        paths.append(path)
    project.log("batch_export", stage=stage, items=len(rows), batches=len(paths), second=second)
    return paths


def _clamp(value, lo=0.0, hi=10.0) -> float:
    return max(lo, min(hi, float(value)))


def import_results(project: Project, out_path: Path) -> dict[str, int]:
    """Read an agent's .out.json and store its results. Ignores ids that were not in the batch."""
    data = json.loads(out_path.read_text(encoding="utf-8"))
    batch_path = out_path.with_name(out_path.name.replace(".out.json", ".json"))
    batch = json.loads(batch_path.read_text(encoding="utf-8"))
    stage, batch_id, model = batch["stage"], batch["batch"], data.get("model", "")
    allowed = {item["id"] for item in batch["items"]}
    conn, now = project.conn, utc_now()
    if stage == "triage":
        keep = {i for i in data.get("keep", []) if i in allowed}
        keep = set(sorted(keep)[: max(batch.get("keep_max", len(keep)), 0)])
        add_scores(project, "triage", [(i, "keep", 1 if i in keep else 0) for i in allowed], model, batch_id)
        conn.executemany("UPDATE candidate SET status = 'culled' WHERE id = ? AND status = 'ready'",
                         [(i,) for i in allowed - keep])
        conn.commit()
        project.log("batch_import", batch=batch_id, model=model, results=len(keep), missing=0, ignored=0)
        return {"stage": stage, "results": len(keep), "ignored": len(data.get("keep", [])) - len(keep),
                "missing": 0}
    results = [r for r in data.get("results", []) if r.get("id") in allowed]
    cutoff = project.config().get("slop_cutoff", 65)
    if stage == "slop":
        # A second-opinion batch (slop2- id) adds to the name's judge scores. The gate uses their mean.
        add_scores(project, "slop", [(r["id"], "judge", _clamp(r["slop"])) for r in results], model, batch_id)
        scores = slop_scores(project)
        scored = set(latest_scores(project, "creative"))
        second = batch_id.startswith(SECOND_OPINION_PREFIX)
        for r in results:
            flags = [f for f in r.get("flags", []) if f]
            if second:
                # Keep the first judge's flags and add the new ones.
                old = conn.execute("SELECT slop_flags FROM candidate WHERE id = ?", (r["id"],)).fetchone()[0] or ""
                kept = [f for f in old.split(", ") if f]
                flags = kept + [f for f in flags if f not in kept]
            flags = ", ".join(flags)[:300]
            final = _final(scores, r["id"])
            # A rejudged name that passes goes back to 'scored' if it already has creative scores.
            status = "slop" if final >= cutoff else "scored" if r["id"] in scored else "judged"
            conn.execute("UPDATE candidate SET status = ?, slop_flags = ? WHERE id = ? "
                         "AND status IN ('ready', 'judged', 'scored', 'slop')", (status, flags, r["id"]))
    elif stage == "score":
        rows = [(r["id"], c, _clamp(r[c])) for r in results for c in CRITERIA if c in r]
        add_scores(project, "creative", rows, model, batch_id)
        conn.executemany("UPDATE candidate SET status = 'scored' WHERE id = ? AND status = 'judged'",
                         [(r["id"],) for r in results])
    elif stage == "critic":
        conn.executemany(
            "INSERT OR REPLACE INTO critique (candidate_id, verdict, strengths, weaknesses, tradeoffs, model, "
            "created_at) VALUES (?,?,?,?,?,?,?)",
            [(r["id"], r.get("verdict", ""), r.get("strengths", ""), r.get("weaknesses", ""),
              r.get("tradeoffs", ""), model, now) for r in results])
        if any("score" in r for r in results):
            add_scores(project, "critic", [(r["id"], "total", _clamp(r["score"])) for r in results if "score" in r],
                       model, batch_id)
    elif stage in ("research", "screen"):
        depth = "full" if stage == "research" else "screen"
        for r in results:
            findings = r.get("findings") or [{"kind": "search", "finding": "no relevant collision found",
                                              "risk": "none", "source_url": "", "verified": False}]
            for f in findings:
                risk = f.get("risk", "unknown") if f.get("risk") in RISKS else "unknown"
                conn.execute(
                    "INSERT INTO research (candidate_id, kind, finding, risk, source_url, verified, depth, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (r["id"], f.get("kind", "search"), f.get("finding", ""), risk, f.get("source_url", ""),
                     1 if f.get("verified") else 0, depth, now))
    conn.commit()
    counts = {"stage": stage, "results": len(results), "ignored": len(data.get("results", [])) - len(results),
              "missing": len(allowed - {r["id"] for r in results})}
    project.log("batch_import", batch=batch_id, model=model, **{k: v for k, v in counts.items() if k != "stage"})
    return counts


def regate(project: Project, cutoff: float | None = None) -> dict[str, int]:
    """Re-apply the slop cutoff to judged names from stored scores, without asking the judge again.

    Names with a second opinion are gated on the mean of their judge scores."""
    cutoff = cutoff if cutoff is not None else project.config().get("slop_cutoff", 65)
    scores = slop_scores(project)
    moved = {"to_slop": 0, "to_judged": 0}
    for row in project.rows("SELECT id, status FROM candidate WHERE status IN ('slop', 'judged')"):
        s = scores.get(row["id"], {})
        if "judge" not in s:
            continue
        new = "slop" if _final(scores, row["id"]) >= cutoff else "judged"
        if new != row["status"]:
            project.conn.execute("UPDATE candidate SET status = ? WHERE id = ?", (new, row["id"]))
            moved["to_slop" if new == "slop" else "to_judged"] += 1
    project.conn.commit()
    project.log("regate", cutoff=cutoff, **moved)
    return moved


def pending(project: Project) -> list[Path]:
    """Batch files that have no results yet."""
    return sorted(p for p in project.batches.glob("*-r*-[0-9][0-9][0-9].json")
                  if not p.with_name(p.name.replace(".json", ".out.json")).exists())
