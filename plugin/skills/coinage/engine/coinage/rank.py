"""Scoring math done in code: weighted creative totals, slop blend, preference and the leaderboard.

The five measures stay separate. The sort key is only an ordering convenience and is never stored as a score.
"""

from __future__ import annotations

import json

from . import domains as dom
from .phonetics import normalize, similarity, syllable_count
from .slop import final_slop
from .store import DEFAULT_WEIGHTS, Project, latest_scores, slop_scores

RISK_ORDER = ["none", "low", "unknown", "medium", "high"]


def creative_total(criteria: dict[str, float], weights: dict[str, float] | None = None) -> float | None:
    """Weighted 0..100 total from 0..10 criterion scores. Missing criteria are left out of the weight sum."""
    weights = weights or DEFAULT_WEIGHTS
    present = {k: w for k, w in weights.items() if k in criteria}
    if not present:
        return None
    total = sum(criteria[k] * w for k, w in present.items()) / sum(present.values())
    return round(total * 10, 1)


def features(norm: str, strategy: str = "") -> set[str]:
    """Taste features compared between a candidate and the user's favorites or rejects."""
    return {f"h:{norm[:3]}", f"t:{norm[-3:]}", f"s:{syllable_count(norm)}", f"l:{min(len(norm) // 3, 4)}",
            f"e:{'v' if norm[-1:] in 'aeiouy' else 'c'}", f"f:{norm[:1]}", f"g:{strategy}"}


def taste_similarity(a: tuple[str, str], b: tuple[str, str]) -> float:
    """0..1 blend of sound similarity and shared structural features."""
    fa, fb = features(*a), features(*b)
    return 0.5 * similarity(a[0], b[0]) + 0.5 * len(fa & fb) / len(fa | fb)


def preference_scores(project: Project, candidates: list[dict]) -> dict[int, int]:
    """-100..100: closeness to favorites/shortlist minus closeness to rejects. Empty when there is no feedback."""
    rows = project.rows(
        "SELECT c.id, c.norm, c.strategy, f.action FROM feedback f JOIN candidate c ON c.id = f.candidate_id "
        "WHERE f.id IN (SELECT MAX(id) FROM feedback WHERE action != 'note' GROUP BY candidate_id)")
    liked = [(r["norm"], r["strategy"]) for r in rows if r["action"] in ("favorite", "shortlist")]
    disliked = [(r["norm"], r["strategy"]) for r in rows if r["action"] == "reject"]
    if not liked and not disliked:
        return {}
    out = {}
    for c in candidates:
        me = (c["norm"], c["strategy"])
        pos = max((taste_similarity(me, x) for x in liked), default=0.0)
        neg = max((taste_similarity(me, x) for x in disliked), default=0.0)
        out[c["id"]] = int(round(100 * (pos - neg)))
    return out


DEPTH_ORDER = ["quick", "screen", "full"]


def collision_labels(project: Project) -> dict[int, str]:
    """Collision label per candidate.

    The quick code check and the agent screen combine as worst-of: a live check showed the screener can miss a
    collision the code found (an exact-name app on the App Store), so its "none" must not erase that fact. Full research
    supersedes both. A high risk found at any level always stands."""
    rows: dict[int, dict[str, list[str]]] = {}
    for r in project.rows("SELECT candidate_id, risk, depth FROM research"):
        depth = r["depth"] if r["depth"] in DEPTH_ORDER else "full"
        risk = r["risk"] if r["risk"] in RISK_ORDER else "unknown"
        rows.setdefault(r["candidate_id"], {}).setdefault(depth, []).append(risk)
    out: dict[int, str] = {}
    for cid, by_depth in rows.items():
        if "full" in by_depth:
            risks = by_depth["full"]
        else:
            risks = by_depth.get("quick", []) + by_depth.get("screen", [])
            # A failed quick lookup is superseded once the screener has looked.
            if "screen" in by_depth:
                risks = [x for x in by_depth.get("quick", []) if x != "unknown"] + by_depth["screen"]
        label = max(risks, key=RISK_ORDER.index)
        if any("high" in v for v in by_depth.values()):
            label = "high"
        out[cid] = label
    return out


def domain_summary(project: Project, cid: int, rules: dict) -> tuple[int | None, list[dict]]:
    """Availability score and the checked variants for one candidate."""
    rows = project.rows(
        "SELECT cd.domain, cd.kind, dc.status, dc.confidence, dc.method, dc.evidence, dc.checked_at "
        "FROM candidate_domain cd JOIN domain_check dc ON dc.domain = cd.domain WHERE cd.candidate_id = ?", (cid,))
    if not rows:
        return None, []
    results = [dom.DomainResult(domain=r["domain"], status=r["status"], confidence=r["confidence"],
                                method=r["method"], evidence=r["evidence"], checked_at=r["checked_at"], details={})
               for r in rows]
    return dom.availability_score(results, rules), [dict(r) for r in rows]


def leaderboard(project: Project, statuses: tuple[str, ...] = ("scored", "shortlisted", "favorite"),
                limit: int | None = None, current_round: bool = False) -> list[dict]:
    """All measures per candidate, ordered by a transparent sort key.

    current_round: only this round's names plus favorites and shortlist. Earlier rounds may have been scored
    against an older brief, so selection stages use this."""
    config = project.config()
    weights, rules = config["weights"], config["domains"]
    marks = ",".join("?" * len(statuses))
    cands = [dict(r) for r in project.rows(
        f"SELECT id, name, norm, strategy, sources_json, rationale, status, slop_flags, warnings, round, generator, "
        f"direction FROM candidate WHERE status IN ({marks})", statuses)]
    if current_round:
        cands = [c for c in cands if c["round"] == project.round or c["status"] in ("favorite", "shortlisted")]
    creative = latest_scores(project, "creative")
    judge_scores = slop_scores(project)
    critic = {r["candidate_id"]: dict(r) for r in project.rows("SELECT * FROM critique")}
    prefs = preference_scores(project, cands)
    collisions = collision_labels(project)
    seen = {r["candidate_id"]: r["n"] for r in project.rows(
        "SELECT candidate_id, COUNT(*) AS n FROM sighting GROUP BY candidate_id")}
    out = []
    for c in cands:
        cid = c["id"]
        s = judge_scores.get(cid, {})
        avail, doms = domain_summary(project, cid, rules)
        row = {
            **c, "sources": json.loads(c.pop("sources_json") or "[]"),
            "creative": creative_total(creative.get(cid, {}), weights), "criteria": creative.get(cid, {}),
            "slop": final_slop(s.get("judge"), s.get("code", 0)), "preference": prefs.get(cid),
            "availability": avail, "domains": doms, "collision": collisions.get(cid, "unchecked"),
            "critique": critic.get(cid), "convergence": seen.get(cid, 0),
        }
        row["sort_key"] = sort_key(row, rules)
        out.append(row)
    out.sort(key=lambda r: r["sort_key"], reverse=True)
    return out[:limit] if limit else out


def sort_key(row: dict, rules: dict) -> float:
    """Ordering only: creative, minus excess slop, plus taste, gated by strict domain rules."""
    key = (row["creative"] or 0) - 0.3 * max(0, (row["slop"] or 0) - 40) + 0.15 * (row["preference"] or 0)
    if row["status"] == "favorite":
        key += 15
    if rules.get("mode") in ("exact_com", "exact_any") and row["availability"] == 0:
        key -= 50
    elif rules.get("mode") != "ignore" and row["availability"] == 0:
        key -= 15
    if row["collision"] == "high":
        key -= 30
    verdict = (row.get("critique") or {}).get("verdict")
    key += {"strong": 10, "viable": 0, "weak": -15}.get(verdict, 0)
    return round(key, 2)


def normalize_name(name: str) -> str:
    return normalize(name)
