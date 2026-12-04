"""SQLite storage for a naming project. One database per project; nothing is ever deleted."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS project (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    slug TEXT NOT NULL,
    brief_json TEXT NOT NULL,
    config_json TEXT NOT NULL,
    round INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lexicon (
    id INTEGER PRIMARY KEY,
    word TEXT NOT NULL,
    meaning TEXT, origin TEXT, language TEXT, pronunciation TEXT,
    category TEXT, distance INTEGER DEFAULT 1, note TEXT,
    UNIQUE (word, language)
);
CREATE TABLE IF NOT EXISTS fragment (
    id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    position TEXT NOT NULL,            -- head / tail / any
    impressions TEXT DEFAULT '',       -- comma-separated tags
    source TEXT NOT NULL,              -- general / project:<word> / feedback
    weight REAL DEFAULT 1.0,
    UNIQUE (text, position)
);
CREATE TABLE IF NOT EXISTS candidate (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    norm TEXT NOT NULL UNIQUE,
    phon_key TEXT NOT NULL,
    family_id INTEGER,
    strategy TEXT NOT NULL,
    sources_json TEXT DEFAULT '[]',
    parents_json TEXT DEFAULT '[]',
    rationale TEXT DEFAULT '',
    round INTEGER NOT NULL,
    generator TEXT NOT NULL,           -- algorithm name or agent/model
    status TEXT NOT NULL DEFAULT 'new',
    filter_reason TEXT DEFAULT '',
    slop_flags TEXT DEFAULT '',        -- judge's named slop patterns, comma-separated
    warnings TEXT DEFAULT '',          -- code warnings for the user and critic, e.g. starts with a rude word
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_candidate_status ON candidate(status);
CREATE INDEX IF NOT EXISTS ix_candidate_phon ON candidate(phon_key);
CREATE TABLE IF NOT EXISTS score (
    id INTEGER PRIMARY KEY,
    candidate_id INTEGER NOT NULL REFERENCES candidate(id),
    kind TEXT NOT NULL,                -- slop / creative / critic / preference / availability
    criterion TEXT NOT NULL,           -- e.g. memorability, total, judge
    value REAL NOT NULL,
    model TEXT DEFAULT '',
    batch TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_score_cand ON score(candidate_id, kind);
CREATE TABLE IF NOT EXISTS candidate_domain (
    candidate_id INTEGER NOT NULL REFERENCES candidate(id),
    domain TEXT NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY (candidate_id, domain)
);
CREATE TABLE IF NOT EXISTS research (
    id INTEGER PRIMARY KEY,
    candidate_id INTEGER NOT NULL REFERENCES candidate(id),
    kind TEXT NOT NULL,                -- company / product / trademark / app / handle / package / language / search
    finding TEXT NOT NULL,
    risk TEXT DEFAULT 'unknown',       -- none / low / medium / high / unknown
    source_url TEXT DEFAULT '',
    verified INTEGER DEFAULT 0,        -- 1 = fact seen at source, 0 = interpretation
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS critique (
    candidate_id INTEGER PRIMARY KEY REFERENCES candidate(id),
    verdict TEXT, strengths TEXT, weaknesses TEXT, tradeoffs TEXT, model TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY,
    candidate_id INTEGER NOT NULL REFERENCES candidate(id),
    action TEXT NOT NULL,              -- favorite / shortlist / reject / note / clear
    reason TEXT DEFAULT '',
    note TEXT DEFAULT '',
    round INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS direction (
    id INTEGER PRIMARY KEY,
    label TEXT NOT NULL UNIQUE,        -- short handle, e.g. "hand ledger"
    idea TEXT NOT NULL,                -- one sentence: what names in this direction do
    samples_json TEXT DEFAULT '[]',    -- example names shown to the user
    fit TEXT DEFAULT '',               -- why it suits the brief
    risk TEXT DEFAULT '',              -- what could go wrong
    source TEXT NOT NULL,              -- scout / user
    status TEXT NOT NULL DEFAULT 'proposed',  -- proposed / chosen / dropped
    round INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS riff (
    id INTEGER PRIMARY KEY,
    text TEXT NOT NULL UNIQUE,         -- a root ("tally") or a whole name the user offered ("Tallywick")
    kind TEXT NOT NULL,                -- root / name
    note TEXT DEFAULT '',
    round INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sighting (
    candidate_id INTEGER NOT NULL REFERENCES candidate(id),
    generator TEXT NOT NULL,           -- every independent generator that produced this name
    PRIMARY KEY (candidate_id, generator)
);
CREATE TABLE IF NOT EXISTS baseline (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    norm TEXT NOT NULL,
    source TEXT NOT NULL               -- which cold generator produced it
);
CREATE TABLE IF NOT EXISTS event (
    id INTEGER PRIMARY KEY,
    stage TEXT NOT NULL,
    data_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

DEFAULT_WEIGHTS = {
    "memorability": 18, "phonetic": 12, "distinctiveness": 14, "resonance": 14, "spellability": 10,
    "extensibility": 8, "emotion": 8, "timelessness": 8, "visual": 8,
}

DEFAULT_CONFIG: dict[str, Any] = {
    "weights": DEFAULT_WEIGHTS,
    "domains": {
        "mode": "modifier_ok", "tlds": ["com", "app", "io", "ai", "co"], "exclude_tlds": [],
        "prefixes": ["get", "use", "try"], "suffixes": ["app", "hq", "studio"],
        "budget": {"acquire": None, "renew": None},
    },
    "structure": {"min_len": 4, "max_len": 12, "max_syllables": 4, "max_words": 1, "ascii_only": True},
    "banned": [],                      # substrings or regexes (prefix with re:) the user never wants
    "budget": {"generate": 4000, "triage": 3000, "slop_gate": 600, "score": 250, "domains": 40, "screen": 40,
               "research": 8, "critic": 12},
    "explore_share": 0.25,
    "slop_cutoff": 65,
    "slop_band": [55, 75],             # final slop range (inclusive) that gets a second, isolated judge opinion
}


def utc_now() -> str:
    """Current UTC time as an ISO string, second precision."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def slugify(text: str) -> str:
    """Lowercase, hyphen-separated slug for folder names."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "project"


def coinage_home() -> Path:
    """Root folder for all projects; COINAGE_HOME overrides ~/.coinage."""
    return Path(os.environ.get("COINAGE_HOME", Path.home() / ".coinage"))


def deep_merge(base: dict, override: dict) -> dict:
    """Return base updated recursively with override."""
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


@dataclass
class Project:
    """An open naming project: its folder and database connection."""

    slug: str
    path: Path
    conn: sqlite3.Connection

    @property
    def batches(self) -> Path:
        path = self.path / "batches"
        path.mkdir(exist_ok=True)
        return path

    def brief(self) -> dict:
        return json.loads(self.conn.execute("SELECT brief_json FROM project").fetchone()[0])

    def config(self) -> dict:
        stored = json.loads(self.conn.execute("SELECT config_json FROM project").fetchone()[0])
        return deep_merge(DEFAULT_CONFIG, stored)

    def set_config(self, config: dict) -> None:
        self.conn.execute("UPDATE project SET config_json = ?", (json.dumps(config),))
        self.conn.commit()

    def set_brief(self, brief: dict) -> None:
        self.conn.execute("UPDATE project SET brief_json = ?", (json.dumps(brief),))
        self.conn.commit()

    @property
    def round(self) -> int:
        return self.conn.execute("SELECT round FROM project").fetchone()[0]

    def next_round(self) -> int:
        self.conn.execute("UPDATE project SET round = round + 1")
        self.conn.commit()
        return self.round

    def log(self, event: str, /, **data: Any) -> None:
        """Record a metrics event."""
        self.conn.execute("INSERT INTO event (stage, data_json, created_at) VALUES (?, ?, ?)",
                          (event, json.dumps(data), utc_now()))
        self.conn.commit()

    def rows(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, tuple(params)).fetchall()


def connect(path: Path) -> sqlite3.Connection:
    """Open a project database with row access by name and the schema in place."""
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    try:
        from . import domains
        domains.ensure_schema(conn)
    except ImportError:
        pass
    return conn


MIGRATIONS = [
    # (table, column, definition) added after the first release; older databases get them on open.
    ("candidate", "slop_flags", "TEXT DEFAULT ''"),
    ("candidate", "direction", "TEXT DEFAULT ''"),
    ("candidate", "warnings", "TEXT DEFAULT ''"),
    ("research", "depth", "TEXT DEFAULT 'full'"),   # quick (code) / screen (fast agent) / full
]


def _migrate(conn: sqlite3.Connection) -> None:
    for table, column, definition in MIGRATIONS:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    conn.commit()


def create_project(name: str, brief: dict, config: dict | None = None) -> Project:
    """Create a project folder and database. Fails if the slug already exists."""
    slug = slugify(name)
    path = coinage_home() / "projects" / slug
    if (path / "coinage.db").exists():
        raise FileExistsError(f"project '{slug}' already exists at {path}")
    path.mkdir(parents=True, exist_ok=True)
    conn = connect(path / "coinage.db")
    conn.execute("INSERT INTO project (id, slug, brief_json, config_json, created_at) VALUES (1, ?, ?, ?, ?)",
                 (slug, json.dumps(brief), json.dumps(config or {}), utc_now()))
    conn.commit()
    return Project(slug, path, conn)


def open_project(slug: str | None = None) -> Project:
    """Open a project by slug, or the most recently modified one when slug is None."""
    root = coinage_home() / "projects"
    if slug is None:
        dbs = sorted(root.glob("*/coinage.db"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not dbs:
            raise FileNotFoundError(f"no projects under {root}; run 'init' first")
        path = dbs[0].parent
    else:
        path = root / slugify(slug)
        if not (path / "coinage.db").exists():
            raise FileNotFoundError(f"project '{slug}' not found under {root}")
    return Project(path.name, path, connect(path / "coinage.db"))


def latest_scores(project: Project, kind: str) -> dict[int, dict[str, float]]:
    """Most recent value per (candidate, criterion) for one score kind."""
    rows = project.rows(
        "SELECT candidate_id, criterion, value FROM score WHERE kind = ? ORDER BY id", (kind,))
    out: dict[int, dict[str, float]] = {}
    for row in rows:
        out.setdefault(row["candidate_id"], {})[row["criterion"]] = row["value"]
    return out


SECOND_OPINION_PREFIX = "slop2-"   # batch ids of second-opinion slop batches


def slop_scores(project: Project) -> dict[int, dict[str, float]]:
    """Latest slop scores per candidate, with 'judge' as the mean of the current judge opinions.

    'opinions' holds how many judge scores the mean uses. A normal slop batch (first pass or rejudge) starts a new set
    of opinions, so a rejudge replaces older verdicts. A second-opinion batch adds to the current set."""
    rows = project.rows(
        "SELECT candidate_id, criterion, value, batch FROM score WHERE kind = 'slop' ORDER BY id")
    out: dict[int, dict[str, float]] = {}
    judges: dict[int, list[float]] = {}
    for row in rows:
        cid = row["candidate_id"]
        if row["criterion"] != "judge":
            out.setdefault(cid, {})[row["criterion"]] = row["value"]
        elif (row["batch"] or "").startswith(SECOND_OPINION_PREFIX) and cid in judges:
            judges[cid].append(row["value"])
        else:
            judges[cid] = [row["value"]]
    for cid, values in judges.items():
        out.setdefault(cid, {}).update(judge=sum(values) / len(values), opinions=len(values))
    return out


def add_scores(project: Project, kind: str, items: Iterable[tuple[int, str, float]], model: str = "",
               batch: str = "") -> int:
    """Insert (candidate_id, criterion, value) rows for one score kind."""
    now = utc_now()
    data = [(cid, kind, crit, float(val), model, batch, now) for cid, crit, val in items]
    project.conn.executemany(
        "INSERT INTO score (candidate_id, kind, criterion, value, model, batch, created_at) VALUES (?,?,?,?,?,?,?)",
        data)
    project.conn.commit()
    return len(data)
