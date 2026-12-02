"""Early collision screen: cheap checks before names get polished.

In the first real project most high scorers died at full research (Lyrebird, Earful, Kotodama, Pindrop) after
scoring, domain checks and critique had already been spent on them. The screen runs right after scoring:

1. Code, free: Apple's public App Store search and the exact .com status from the domain checks.
2. A fast screener agent: one or two web searches per name (see agents/coinage-screener.md).

Findings go in the research table: depth 'quick' for code checks, 'screen' for the screener agent. Full research then only looks at names the screen did not
mark high risk.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import rank
from .phonetics import normalize
from .store import Project, utc_now

ITUNES = "https://itunes.apple.com/search?term={term}&entity=software&country=us&limit=15"
USER_AGENT = "coinage-naming/0.1 (+https://github.com)"
POPULAR_RATINGS = 1000          # an exact-name app with this many ratings is a well-known product
_lock = threading.Lock()
_last_call = [0.0]
MIN_INTERVAL = 0.35             # Apple throttles bursts; stay well under ~20 calls a minute per worker pool


def _get_json(url: str, timeout: float = 15) -> dict | None:
    with _lock:
        wait = MIN_INTERVAL - (time.monotonic() - _last_call[0])
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.monotonic()
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except Exception:  # network errors, throttling, bad JSON: retry, then give up honestly
            time.sleep(1.5 * (attempt + 1))
    return None


def title_matches(name: str, title: str) -> str | None:
    """'lead' when the title starts with the name, 'contains' when it appears as whole words elsewhere."""
    target = normalize(name)
    words = [normalize(w) for w in re.split(r"[^A-Za-z0-9]+", title) if normalize(w)]
    for start in range(len(words)):
        joined = ""
        for end in range(start, min(start + 4, len(words))):
            joined += words[end]
            if joined == target:
                return "lead" if start == 0 else "contains"
            if len(joined) >= len(target):
                break
    return None


def appstore_findings(name: str) -> list[dict] | None:
    """App Store apps whose title uses the name. None when the lookup failed (never treated as clear)."""
    data = _get_json(ITUNES.format(term=urllib.parse.quote(name)))
    if data is None:
        return None
    out = []
    for app in data.get("results", []):
        where = title_matches(name, app.get("trackName", ""))
        if not where:
            continue
        ratings = int(app.get("userRatingCount") or 0)
        # Code never says "high": it cannot judge category relevance (a war game called Armchair Commander should
        # not sink Armchair for an audio app). It hands the facts to the screener agent, which can.
        risk = "medium" if where == "lead" else "low"
        popular = " popular;" if ratings >= POPULAR_RATINGS else ""
        out.append({
            "kind": "app", "risk": risk, "verified": True, "source_url": app.get("trackViewUrl", ""),
            "finding": f"App Store:{popular} '{app.get('trackName')}' by {app.get('sellerName', '?')} "
                       f"({app.get('primaryGenreName', '?')}, {ratings} ratings)",
        })
    return out


def live_com_finding(project: Project, cid: int, norm: str) -> dict | None:
    """The exact .com pointing at a real host is a hint that someone already uses the name."""
    row = project.conn.execute("SELECT status FROM domain_check WHERE domain = ?", (f"{norm}.com",)).fetchone()
    if row and row["status"] == "registered_active":
        return {"kind": "company", "risk": "low", "verified": True, "source_url": f"https://{norm}.com",
                "finding": f"{norm}.com points at a web host, not a parking or sale service "
                           "(site not visited; full research checks it)"}
    return None


def run(project: Project, limit: int | None = None, workers: int = 3) -> dict[str, int]:
    """Code screen for the top names that have not been screened yet."""
    limit = limit or project.config()["budget"].get("screen", 40)
    screened = {r["candidate_id"] for r in project.rows("SELECT DISTINCT candidate_id FROM research WHERE depth = 'quick'")}
    board = [r for r in rank.leaderboard(project, current_round=True) if r["id"] not in screened][:limit]
    now = utc_now()
    counts = {"names": len(board), "app_hits": 0, "live_com": 0, "lookup_failed": 0}

    def one(row: dict) -> tuple[dict, list[dict] | None]:
        return row, appstore_findings(row["name"])

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one, board))
    for row, apps in results:
        findings = []
        if apps is None:
            counts["lookup_failed"] += 1
            findings.append({"kind": "app", "risk": "unknown", "verified": False, "source_url": "",
                             "finding": "App Store lookup failed; not checked"})
        else:
            findings += apps
            counts["app_hits"] += len(apps)
            if not apps:
                findings.append({"kind": "app", "risk": "none", "verified": True, "source_url": "",
                                 "finding": "App Store (US): no app title uses this name"})
        if (com := live_com_finding(project, row["id"], row["norm"])):
            findings.append(com)
            counts["live_com"] += 1
        project.conn.executemany(
            "INSERT INTO research (candidate_id, kind, finding, risk, source_url, verified, depth, created_at) "
            "VALUES (?,?,?,?,?,?, 'quick', ?)",
            [(row["id"], f["kind"], f["finding"], f["risk"], f["source_url"], 1 if f["verified"] else 0, now)
             for f in findings])
    project.conn.commit()
    project.log("screen", **counts)
    return counts
