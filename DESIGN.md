# Coinage Naming: design

Coinage is a Claude Code plugin. A skill (`/coinage`) runs the naming workflow. A stdlib-only Python engine does
all deterministic work. Subagents do the work that needs language judgment.

Rule: **code does what code can do.** AI writes lexicons, invents names and judges them. Code combines, filters,
deduplicates, computes weighted totals, checks domains and keeps records.

## Layout

```
.claude-plugin/marketplace.json          lets the repo act as its own marketplace; lists plugin/ and plugin-lite/
plugin/                                  the full plugin
plugin/.claude-plugin/plugin.json        plugin manifest
plugin/agents/coinage-*.md               subagents (copies of agent-prompts/, made by tools/sync_agents.py)
plugin/skills/coinage/SKILL.md           orchestration instructions
plugin/skills/coinage/agent-prompts/     agent instructions, source of truth (also used without the plugin)
plugin/skills/coinage/references/*.md    stage guides the skill and agents read
plugin/skills/coinage/engine/run.py      CLI entry point: python run.py <command>
plugin/skills/coinage/engine/coinage/    the Python package
plugin/skills/coinage/engine/coinage/data/  general morphology bank, overused-pattern list, rude words
plugin-lite/                             Coinage Lite: same agents, no engine, Markdown and JSON only; submitted to the directory
plugin-lite/skills/coinage-lite/         lite skill, lite-only agent prompts, references (some generated)
docs/                                    GitHub Pages site and brand files (not part of the plugin)
tests/                                   unittest suite (python -m unittest discover tests)
```

Python 3.10+. Standard library only. No `pip install`, ever.

## Project storage

Each naming project lives in `$COINAGE_HOME/projects/<slug>/` (default `~/.coinage`):

```
coinage.db      SQLite: everything below
batches/        JSON files exchanged with subagents (in: <stage>-NNN.json, out: <stage>-NNN.out.json)
review.html     generated review page
```

## Data model (SQLite)

| Table | Purpose |
|---|---|
| project | slug, brief JSON, config JSON (weights, domain rules, budgets) |
| lexicon | word, meaning, origin, language, pronunciation, category, distance (0 direct .. 3 far), note |
| fragment | text, position (head/tail/any), impressions, source (general or project) |
| candidate | name, norm, phonetic key, family, strategy, sources, parents, round, generator, status, filter reason, slop flags, warnings |
| score | candidate, kind (slop/creative/critic/preference), criterion, value, model, batch, timestamp |
| domain_check | cache: domain, status, confidence, method, evidence, checked_at (owned by `domains.py`) |
| candidate_domain | candidate to domain variant link |
| research | candidate, kind, finding, source URL, verified flag |
| feedback | candidate, action (favorite/shortlist/reject/note), reason, note, round |
| event | metrics log: stage, counts, cost notes, duration |

Candidate statuses: `new` → `filtered` (dropped by code, reason kept) | `variant` (same sound family as a leader) |
`ready` → `culled` (code name triage skipped) | `slop` (dropped by slop gate) | `judged` → `scored` → `shortlisted` |
`favorite` | `rejected`. Nothing is deleted.

## Separate measures (never collapsed)

| Measure | Source | Range |
|---|---|---|
| creative | scorer criteria, weighted total computed in code | 0–100 |
| slop | slop judge (0–10) blended with code signals (overused fragments, baseline similarity) | 0–100, higher = worse |
| preference | similarity to favorites minus similarity to rejects (code) | -100–100 |
| availability | domain results against the project's domain rules (code) | 0–100, or null if unchecked |
| collision | researcher findings: none / low / medium / high / unknown | label |

Default creative weights: memorability 20, phonetic 15, distinctiveness 15, resonance 15, spellability 10,
extensibility 10, emotion 10, visual 5. Configurable per project.

## Pipeline

1. Brief: positioning statement and a plain-language "bar test" line come first, then the interview; the skill
   writes `brief.json` and runs `coinage init`. The lexicographer mines the positioning's own words (synonyms,
   antonyms, associations, other languages). Positioning-first, the timelessness criterion, the phone test and
   the finalist test kit come from Arielle Jackson's First Round naming guide.
2. Baseline: 3 isolated cheap subagents name the product cold. Their names become the project's slop baseline,
   the concrete answer to "would several models predictably generate this?"
3. Lexicon: lexicographer agent writes a lexicon JSON across the brief's categories; `coinage lexicon import`.
4. Morphology: `coinage morph` extracts syllable-aware fragments from the lexicon and merges the general bank.
4b. Directions: the scout agent proposes 6–8 territories with 3 sample names each; the user picks 2–3 (or adds their
   own) before any volume. Chosen directions and user riffs are written into the brief (`directions`, `seeds`), so
   every generator sees them. Added after the first real project, where a brief that leaned the wrong way cost a
   full round and the winning name came from the user's own riff.
5. Generate: code strategies (recombination, weighted random, portmanteau, mutation, truncation, dictionary lift)
   produce thousands; generator agents add conceptual, collision, linguistic, phonetics-first and unconstrained
   names; `coinage candidates import`.
6. Filter (code): exact and phonetic duplicates into families, structure rules, pronounceability, banned patterns,
   rude words, prior rejects, baseline proximity. The rude-word check (`rude.py`, list in `data/rude_words.txt`)
   filters a name that is or sounds like a rude English word: same sound spelling, one near-sound swap (b/p, d/t,
   close vowels) for words of 5+ sound letters, any one edit for 6+. Strong words (4+ letters) that start or end
   a name, or (5+ letters) sit inside it, only add a warning for the review page and the critic. Short words (ass,
   tit) count only as the whole name, so Class and Titan pass. Added after "Pondage" reached 12th place in a demo
   run with no check, because it sounds like "bondage". Tuned on 5,333 names; looser rules flagged Tick, Tide,
   Base and Com. Before this, rude meanings were checked only late, by the researcher (top 8) and critic (top 12).
7. Triage and slop gate. Code-made names first go to cheap triage agents (Haiku, batches of 300) that keep at
   most 12%; the rest become `culled`. First real run: combinatorial strategies were 84–100% slop when judged
   untriaged, so triage keeps the expensive judge for the few finds. All agent-made names skip triage and are
   always judged. Then `batch export --stage slop`, slop judge agents return scores, `batch import`. Cutoff 65
   (judge 7+ is cut; 5–6 is penalized in ranking). `regate --cutoff` re-applies a new cutoff from stored scores.
   One judge is noisy near the cutoff, so names with a final slop of 55–75 (`slop_band`) get a second, isolated
   judge (`batch export --stage slop --second`, batch ids `slop2-`, about a quarter clear passes and clear slop mixed
   in). The gate and `regate` then use the mean of the judge scores. A normal slop batch or rejudge starts over.
8. Score: blinded batches (names only, shuffled, no strategy) to scorer agents; weighted totals in code.
9. Domains (code): RDAP, WHOIS, DNS fingerprint on the top N, per domain rules. Order is configurable: strict
   exact-.com projects check domains before scoring.
10. Screen, then research. `screen` (code, free) checks the top 40 against Apple's public App Store search and the
    exact .com status; the screener agent (Haiku, batches of 10) runs one or two web searches per name. Names
    marked high risk skip full research. Research rows carry a depth (quick / screen / full); labels use the deepest
    level, but a high risk at any level stands. Added after the first project, where most top scorers died at full
    research after scoring, domains and critique had been spent on them.
    Full research: researcher agent investigates the survivors with web search; findings carry sources.
11. Critic: a stronger model reviews the top 10–15 with trade-offs.
12. Review: `coinage review` writes review.html; user favorites/rejects with reasons in chat or by pasting the
    page's feedback block; `coinage feedback`.
12b. Test kit: for 3-5 finalists, `coinage testkit` writes a one-page human test script: pick alone first, say it
    out loud, phone test, blind reaction, next-day recall, bad-meaning check. Results come back as feedback notes.
13. Evolve: `coinage evolve` mutates and recombines favorites, keeps a fixed share (default 25%) for unrelated
    exploration, and starts the next round at step 5.

## Domain engine contract (`coinage/domains.py`)

```python
STATUSES = ("likely_available", "registered_active", "registered_parked", "for_sale", "reserved",
            "registered", "unknown")

@dataclass
class DomainResult:
    domain: str; status: str; confidence: str  # high / medium / low
    method: str          # rdap / whois / dns, the decisive one (old cached rows may say http)
    evidence: str        # short human-readable note
    checked_at: str      # UTC ISO
    details: dict        # raw-ish observations per method

def ensure_schema(conn: sqlite3.Connection) -> None
def check_domains(domains: list[str], conn: sqlite3.Connection | None = None, *, workers: int = 8,
                  max_age_hours: float = 72, fingerprint: bool = True) -> list[DomainResult]
def domain_variants(name: str, rules: dict) -> list[tuple[str, str]]   # (domain, kind) kind: exact/prefix/suffix/hack
def availability_score(results: list[DomainResult], rules: dict) -> int | None
```

Domain rules (project config):

```json
{"mode": "modifier_ok",           // exact_com | exact_any | exact_preferred | modifier_ok | hacks_ok | ignore
 "tlds": ["com", "app", "io", "ai", "co"], "exclude_tlds": [],
 "prefixes": ["get", "use", "try"], "suffixes": ["app", "hq", "studio"],
 "budget": {"acquire": null, "renew": null}}
```

Interpretation rules: a registry RDAP 404 from an authoritative registry known to answer 404 for unregistered
names is `likely_available` (high confidence when DNS also shows no delegation). No DNS is never proof of
availability on its own. A timeout or unknown reply is `unknown`, never available.
