"""Command line for the Coinage engine. Every command prints short plain text; --json where data is needed."""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from pathlib import Path

from . import batches, filters, morphology, rank, review, screen, store, testkit
from . import directions as dirs
from . import evolve as evo
from . import generate as gen
from .phonetics import normalize

try:
    from . import domains as dom
except ImportError:  # pragma: no cover - domains.py is part of the package
    dom = None


def _load_json(path: str):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _project(args) -> store.Project:
    return store.open_project(getattr(args, "project", None))


def cmd_init(args) -> int:
    brief = _load_json(args.brief)
    config = _load_json(args.config) if args.config else {}
    name = args.name or brief.get("title") or brief.get("product", "project")[:40]
    project = store.create_project(name, brief, config)
    morphology.build_bank(project)
    (project.path / "inputs").mkdir(exist_ok=True)
    print(f"created project '{project.slug}' at {project.path}")
    return 0


def _apply_changes(stored: dict, args) -> dict:
    """Merge --file JSON and --set key.path=JSON pairs into a dict."""
    if args.file:
        stored = store.deep_merge(stored, _load_json(args.file))
    for pair in args.set or []:
        key, _, raw = pair.partition("=")
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        node = stored
        parts = key.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return stored


def cmd_config(args) -> int:
    project = _project(args)
    stored = json.loads(project.conn.execute("SELECT config_json FROM project").fetchone()[0])
    if args.file or args.set:
        project.set_config(_apply_changes(stored, args))
    print(json.dumps(project.config(), indent=1))
    return 0


def cmd_brief(args) -> int:
    """Show or update the brief. Changes apply to everything exported after this point."""
    project = _project(args)
    brief = project.brief()
    if args.file or args.set:
        brief = _apply_changes(brief, args)
        project.conn.execute("UPDATE project SET brief_json = ?", (json.dumps(brief),))
        project.conn.commit()
        project.log("brief", keys=sorted(brief))
    print(json.dumps(brief, indent=1))
    return 0


def cmd_lexicon(args) -> int:
    project = _project(args)
    items = _load_json(args.file)
    items = items.get("words", items) if isinstance(items, dict) else items
    added = 0
    for w in items:
        cur = project.conn.execute(
            "INSERT OR IGNORE INTO lexicon (word, meaning, origin, language, pronunciation, category, distance, note)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (w["word"].strip(), w.get("meaning"), w.get("origin"), w.get("language", "en"), w.get("pronunciation"),
             w.get("category"), int(w.get("distance", 1)), w.get("note")))
        added += cur.rowcount
    project.conn.commit()
    frags = morphology.build_bank(project)
    project.log("lexicon", added=added, total=len(items))
    print(f"lexicon: {added} new words ({len(items)} in file); fragments added: {frags['project']}")
    return 0


def cmd_baseline(args) -> int:
    project = _project(args)
    total = 0
    for path in args.files:
        data = _load_json(path)
        groups = data if isinstance(data, list) and data and isinstance(data[0], dict) else [data]
        for g in groups:
            names = g.get("names", []) if isinstance(g, dict) else g
            source = g.get("source", Path(path).stem) if isinstance(g, dict) else Path(path).stem
            for n in names:
                project.conn.execute("INSERT INTO baseline (name, norm, source) VALUES (?,?,?)",
                                     (n, normalize(n), source))
                total += 1
    project.conn.commit()
    project.log("baseline", names=total)
    print(f"baseline: {total} predictable names stored")
    return 0


def cmd_generate(args) -> int:
    project = _project(args)
    n = args.n or project.config()["budget"]["generate"]
    drafts = gen.generate(project, n, seed=args.seed)
    stats = gen.add_candidates(project, drafts)
    print(f"generated {len(drafts)}: {stats['added']} new, {stats['duplicates']} duplicates")
    return _maybe_filter(project, args)


def cmd_candidates(args) -> int:
    project = _project(args)
    total = {"added": 0, "duplicates": 0}
    for path in args.files:
        data = _load_json(path)
        items = data.get("candidates", data) if isinstance(data, dict) else data
        generator = data.get("generator", "agent") if isinstance(data, dict) else "agent"
        drafts = [gen.Draft(name=i["name"], strategy=i.get("strategy", "agent"), sources=i.get("sources", []),
                            parents=i.get("parents", []), rationale=i.get("rationale", ""),
                            generator=i.get("generator", generator), direction=i.get("direction", ""))
                  for i in items]
        stats = gen.add_candidates(project, drafts)
        total["added"] += stats["added"]
        total["duplicates"] += stats["duplicates"]
    print(f"imported: {total['added']} new, {total['duplicates']} duplicates")
    return _maybe_filter(project, args)


def _maybe_filter(project: store.Project, args) -> int:
    if getattr(args, "no_filter", False):
        return 0
    counts = filters.run(project)
    print("filter: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    return 0


def cmd_directions(args) -> int:
    project = _project(args)
    if args.action == "import":
        stats = dirs.import_directions(project, _load_json(args.items[0]))
        print(f"directions: {stats['directions']} new, {stats['samples']} sample names "
              f"({stats['new_candidates']} new candidates)")
        _maybe_filter(project, args)
    elif args.action == "pick":
        print("chosen: " + ", ".join(dirs.pick(project, args.items)))
    elif args.action == "add":
        label, _, idea = " ".join(args.items).partition(":")
        dirs.add_direction(project, label, idea or label)
        print(f"added and chose '{label.strip()}'")
    rows = dirs.list_directions(project)
    if args.json:
        print(json.dumps(rows, indent=1))
        return 0
    for d in rows:
        samples = ", ".join(s["name"] if isinstance(s, dict) else s for s in d["samples"])
        print(f"{d['id']:>3} [{d['status']:8}] {d['label']}: {d['idea']}")
        if samples:
            print(f"      e.g. {samples}")
    return 0


def cmd_riff(args) -> int:
    project = _project(args)
    stats = dirs.add_riffs(project, args.items, "root" if args.root else "name", args.note or "")
    kind = "root(s)" if args.root else "name(s)"
    print(f"riff: {stats['riffs']} {kind}, {stats['new_candidates']} new candidates")
    return _maybe_filter(project, args) if args.root else 0


def cmd_screen(args) -> int:
    project = _project(args)
    c = screen.run(project, limit=args.top)
    print(f"screened {c['names']} names: {c['app_hits']} App Store title matches, {c['live_com']} live .com sites, "
          f"{c['lookup_failed']} lookups failed")
    high = [r["name"] for r in rank.leaderboard(project, current_round=True) if r["collision"] == "high"]
    if high:
        print("high risk now: " + ", ".join(high))
    return 0


def cmd_testkit(args) -> int:
    project = _project(args)
    path = testkit.write(project, args.names or None, Path(args.out) if args.out else None)
    print(path)
    return 0


def cmd_projects(args) -> int:
    root = store.coinage_home() / "projects"
    names = sorted(p.parent.name for p in root.glob("*/coinage.db"))
    print("\n".join(names) if names else f"no projects yet (they will live in {root})")
    return 0


def cmd_filter(args) -> int:
    project = _project(args)
    if args.refilter:
        # Rules changed (structure, banned words): give previously filtered names another pass.
        cur = project.conn.execute("UPDATE candidate SET status = 'new', filter_reason = '' WHERE status = 'filtered'")
        project.conn.commit()
        print(f"re-checking {cur.rowcount} filtered names")
    return _maybe_filter(project, args)


def cmd_regate(args) -> int:
    project = _project(args)
    if args.cutoff is not None:
        stored = json.loads(project.conn.execute("SELECT config_json FROM project").fetchone()[0])
        stored["slop_cutoff"] = args.cutoff
        project.set_config(stored)
    if args.rescore:
        print(f"recomputed code slop signals for {filters.rescore_code(project)} names")
    moved = batches.regate(project)
    print(f"slop cutoff {project.config()['slop_cutoff']}: {moved['to_judged']} restored, {moved['to_slop']} cut")
    return 0


def cmd_batch(args) -> int:
    project = _project(args)
    if args.action == "export":
        paths = batches.export(project, args.stage, size=args.size, limit=args.limit, rejudge=args.rejudge,
                               second=args.second)
        print(f"{len(paths)} batch file(s):")
        for p in paths:
            print(f"  {p}")
        return 0
    if args.action == "import":
        files = [Path(f) for f in args.files] or sorted(project.batches.glob("*.out.json"))
        done = {json.loads(r["data_json"]).get("batch") for r in project.rows(
            "SELECT data_json FROM event WHERE stage = 'batch_import'")}
        for f in files:
            if f.name.replace(".out.json", "") in done and not args.files:
                continue
            try:
                counts = batches.import_results(project, f)
            except (KeyError, ValueError, json.JSONDecodeError) as exc:
                print(f"  {f.name}: FAILED ({exc})")
                continue
            print(f"  {f.name}: {counts['results']} results, {counts['missing']} missing, {counts['ignored']} ignored")
        queue = batches.second_opinion_queue(project)
        if queue:
            print(f"{len(queue)} name(s) near the slop cutoff need a second opinion: "
                  "'batch export --stage slop --second'")
        return 0
    for p in batches.pending(project):
        print(p)
    return 0


def cmd_domains(args) -> int:
    project = _project(args)
    if dom is None:
        print("domains module missing")
        return 1
    rules = project.config()["domains"]
    if args.check:
        results = dom.check_domains(args.check, project.conn, workers=args.workers,
                                    max_age_hours=0 if args.recheck else 72)
        _print_domains(results)
        return 0
    if args.ids:
        rows = [dict(r) for r in project.rows(
            f"SELECT id, name, norm FROM candidate WHERE id IN ({','.join('?' * len(args.ids))})", args.ids)]
    elif args.source == "judged":
        slop = store.slop_scores(project)
        rows = [dict(r) for r in project.rows("SELECT id, name, norm FROM candidate WHERE status = 'judged'")]
        rows.sort(key=lambda r: slop.get(r["id"], {}).get("judge", 10))
        rows = rows[: args.top or project.config()["budget"]["domains"]]
    else:
        rows = rank.leaderboard(project, limit=args.top or project.config()["budget"]["domains"], current_round=True)
        if not args.recheck:
            rows = [r for r in rows if r["availability"] is None]
    pairs = []
    for r in rows:
        for domain, kind in dom.domain_variants(r["norm"], rules):
            pairs.append((r["id"], domain, kind))
    unique = sorted({d for _, d, _ in pairs})
    print(f"checking {len(unique)} domains for {len(rows)} names...")
    results = dom.check_domains(unique, project.conn, workers=args.workers,
                                max_age_hours=0 if args.recheck else 72)
    project.conn.executemany("INSERT OR REPLACE INTO candidate_domain (candidate_id, domain, kind) VALUES (?,?,?)",
                             pairs)
    project.conn.commit()
    by_status: dict[str, int] = {}
    for res in results:
        by_status[res.status] = by_status.get(res.status, 0) + 1
    project.log("domains", names=len(rows), domains=len(unique), **by_status)
    if args.verbose:
        _print_domains(results)
    print(", ".join(f"{k} {v}" for k, v in sorted(by_status.items())))
    return 0


def _print_domains(results) -> None:
    for r in results:
        print(f"  {r.domain:28} {r.status:18} {r.confidence:6} {r.method:5} {r.evidence}")


def cmd_rank(args) -> int:
    project = _project(args)
    board = rank.leaderboard(project, limit=args.top, current_round=not args.all)
    if args.json:
        print(json.dumps(board, indent=1, default=str))
        return 0
    print(f"{'#':>5}  {'name':16} {'creative':>8} {'slop':>5} {'taste':>6} {'avail':>6}  collision  best domain")
    for r in board:
        best = next((d for d in r["domains"] if "available" in d["status"]), None)
        print(f"{r['id']:>5}  {r['name'][:16]:16} {r['creative'] if r['creative'] is not None else '-':>8} "
              f"{r['slop']:>5} {r['preference'] if r['preference'] is not None else '-':>6} "
              f"{r['availability'] if r['availability'] is not None else '-':>6}  {r['collision']:9}  "
              f"{best['domain'] if best else ''}")
    return 0


def cmd_review(args) -> int:
    project = _project(args)
    path = review.write(project, Path(args.out) if args.out else None, current_round=not args.all)
    print(path)
    return 0


def cmd_feedback(args) -> int:
    project = _project(args)
    text = Path(args.file).read_text(encoding="utf-8") if args.file else (args.text or sys.stdin.read())
    counts = evo.apply_feedback(project, text)
    print("feedback: " + ", ".join(f"{k} {v}" for k, v in counts.items() if v))
    return 0


def cmd_evolve(args) -> int:
    project = _project(args)
    drafts, stats = evo.evolve(project, args.n or project.config()["budget"]["generate"] // 2)
    added = gen.add_candidates(project, drafts)
    print(f"round {stats['round']}: {stats['seeds']} seeds, {added['added']} new names "
          f"({stats['explore']} reserved for exploration)")
    return _maybe_filter(project, args)


def cmd_show(args) -> int:
    project = _project(args)
    tok = args.target.lstrip("#")
    row = project.conn.execute("SELECT * FROM candidate WHERE id = ? OR norm = ?",
                               (int(tok) if tok.isdigit() else -1, normalize(tok))).fetchone()
    if not row:
        print("not found")
        return 1
    cid = row["id"]
    out = dict(row)
    out["scores"] = [dict(r) for r in project.rows("SELECT kind, criterion, value, model, batch FROM score "
                                                   "WHERE candidate_id = ? ORDER BY id", (cid,))]
    out["domains"] = [dict(r) for r in project.rows(
        "SELECT dc.* FROM candidate_domain cd JOIN domain_check dc ON dc.domain = cd.domain "
        "WHERE cd.candidate_id = ?", (cid,))]
    out["research"] = [dict(r) for r in project.rows("SELECT * FROM research WHERE candidate_id = ?", (cid,))]
    out["critique"] = [dict(r) for r in project.rows("SELECT * FROM critique WHERE candidate_id = ?", (cid,))]
    out["feedback"] = [dict(r) for r in project.rows("SELECT * FROM feedback WHERE candidate_id = ?", (cid,))]
    out["family"] = [r["name"] for r in project.rows(
        "SELECT name FROM candidate WHERE phon_key = ? AND id != ?", (row["phon_key"], cid))]
    print(json.dumps(out, indent=1, default=str))
    return 0


def cmd_status(args) -> int:
    project = _project(args)
    counts = {r["status"]: r["n"] for r in project.rows("SELECT status, COUNT(*) AS n FROM candidate GROUP BY status")}
    lex = project.conn.execute("SELECT COUNT(*) FROM lexicon").fetchone()[0]
    base = project.conn.execute("SELECT COUNT(*) FROM baseline").fetchone()[0]
    pend = batches.pending(project)
    print(f"project {project.slug} | round {project.round} | {project.path}")
    print(f"lexicon {lex} | baseline {base} | candidates " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    if pend:
        print(f"pending batches ({len(pend)}):")
        for p in pend:
            print(f"  {p}")
    print("next: " + next_step(project, counts, lex, base, pend))
    return 0


def next_step(project: store.Project, counts: dict, lex: int, base: int, pend: list) -> str:
    """One suggested next command, so the skill always knows where it is."""
    if pend:
        return "run the agents for the pending batches, then 'batch import'"
    if not base:
        return "run 3 coinage-baseline agents, then 'baseline import'"
    if not lex:
        return "run the coinage-lexicographer agent, then 'lexicon import'"
    n_dirs, n_chosen = project.conn.execute(
        "SELECT COUNT(*), SUM(status = 'chosen') FROM direction").fetchone()
    if not n_dirs:
        return "run the coinage-scout agent, then 'directions import' and show the directions to the user"
    if not n_chosen:
        return "ask the user to pick 2-3 directions, then 'directions pick <ids>'"
    total = sum(counts.values())
    if total == 0:
        return "'generate', and run coinage-generator agents, then 'candidates import'"
    if counts.get("new"):
        return "'filter'"
    untriaged = project.conn.execute(
        "SELECT COUNT(*) FROM candidate WHERE status = 'ready' AND generator = 'engine' AND id NOT IN "
        "(SELECT candidate_id FROM score WHERE kind = 'triage')").fetchone()[0]
    triaged_round = project.conn.execute(
        "SELECT COUNT(*) FROM score s JOIN candidate c ON c.id = s.candidate_id WHERE s.kind = 'triage' "
        "AND c.round = ?", (project.round,)).fetchone()[0]
    if untriaged and triaged_round < project.config()["budget"].get("triage", 3000) * 0.9:
        return "'batch export --stage triage'"
    if batches.second_opinion_queue(project):
        return "'batch export --stage slop --second' (second judge for names near the cutoff)"
    if counts.get("judged"):
        return "'batch export --stage score'"
    judged_this_round = project.conn.execute(
        "SELECT COUNT(DISTINCT c.id) FROM candidate c JOIN score s ON s.candidate_id = c.id "
        "WHERE s.kind = 'slop' AND s.criterion = 'judge' AND c.round = ?", (project.round,)).fetchone()[0]
    if counts.get("ready") and judged_this_round < project.config()["budget"]["slop_gate"] * 0.9:
        return "'batch export --stage slop'"
    board = rank.leaderboard(project, limit=project.config()["budget"]["domains"], current_round=True)
    if any(r["availability"] is None for r in board):
        return "'domains'"
    budget = project.config()["budget"]
    depths = {}
    for r in project.rows("SELECT candidate_id, depth FROM research"):
        depths.setdefault(r["candidate_id"], set()).add(r["depth"])
    top_screen = rank.leaderboard(project, limit=budget.get("screen", 40), current_round=True)
    if any("quick" not in depths.get(r["id"], set()) for r in top_screen):
        return "'screen' (free App Store and .com check)"
    if any("screen" not in depths.get(r["id"], set()) and r["collision"] != "high" for r in top_screen):
        return "'batch export --stage screen' (coinage-screener agents)"
    survivors = [r for r in board if r["collision"] != "high"][: budget["research"]]
    if any("full" not in depths.get(r["id"], set()) for r in survivors):
        return "'batch export --stage research'"
    if any(not r["critique"] for r in board[: project.config()["budget"]["critic"]]):
        return "'batch export --stage critic'"
    return "'review', then collect feedback, then 'evolve'"


def cmd_stats(args) -> int:
    project = _project(args)
    rows = [dict(r) for r in project.rows("SELECT id, strategy, status, generator FROM candidate")]
    by: dict[str, dict[str, int]] = {}
    for r in rows:
        by.setdefault(r["strategy"], {}).setdefault(r["status"], 0)
        by[r["strategy"]][r["status"]] += 1
    board = rank.leaderboard(project)
    creative = [r["creative"] for r in board if r["creative"] is not None]
    print(f"{'strategy':18} {'total':>6} {'filtered':>8} {'slop':>5} {'judged+':>7} {'slop rate':>9}")
    for strategy, s in sorted(by.items(), key=lambda kv: -sum(kv[1].values())):
        total = sum(s.values())
        judged_plus = sum(v for k, v in s.items() if k in ("judged", "scored", "shortlisted", "favorite", "rejected"))
        slop_n = s.get("slop", 0)
        rate = f"{100 * slop_n / (slop_n + judged_plus):.0f}%" if slop_n + judged_plus else "-"
        print(f"{strategy:18} {total:>6} {s.get('filtered', 0):>8} {slop_n:>5} {judged_plus:>7} {rate:>9}")
    if creative:
        print(f"creative: n={len(creative)} median={statistics.median(creative):.1f} max={max(creative):.1f}")
    picked = project.conn.execute(
        "SELECT COUNT(DISTINCT candidate_id) FROM feedback WHERE action IN ('favorite','shortlist')").fetchone()[0]
    rejected = project.conn.execute(
        "SELECT COUNT(DISTINCT candidate_id) FROM feedback WHERE action = 'reject'").fetchone()[0]
    print(f"user: {picked} favorites/shortlist, {rejected} rejects")
    events = project.rows("SELECT stage, data_json FROM event WHERE stage IN ('domains', 'batch_import')")
    agent_batches = sum(1 for e in events if e["stage"] == "batch_import")
    lookups = sum(json.loads(e["data_json"]).get("domains", 0) for e in events if e["stage"] == "domains")
    print(f"agent batches imported: {agent_batches} | domain lookups: {lookups}")
    return 0


def cmd_export(args) -> int:
    project = _project(args)
    board = rank.leaderboard(project, statuses=tuple(args.status.split(",")))
    out = Path(args.out)
    if out.suffix == ".csv":
        with out.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "name", "status", "strategy", "creative", "slop", "preference", "availability",
                        "collision", "domains"])
            for r in board:
                w.writerow([r["id"], r["name"], r["status"], r["strategy"], r["creative"], r["slop"],
                            r["preference"], r["availability"], r["collision"],
                            "; ".join(f"{d['domain']}={d['status']}" for d in r["domains"])])
    else:
        out.write_text(json.dumps(board, indent=1, default=str), encoding="utf-8")
    print(out)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="coinage", description="Coinage Naming engine")
    p.add_argument("--project", help="project slug (default: most recent)")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("init", help="create a project from a brief JSON")
    s.add_argument("--brief", required=True)
    s.add_argument("--config")
    s.add_argument("--name")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("config", help="show or change project config")
    s.add_argument("--set", action="append", metavar="KEY=JSON")
    s.add_argument("--file")
    s.set_defaults(fn=cmd_config)

    s = sub.add_parser("brief", help="show or update the brief (merge a JSON file or set keys)")
    s.add_argument("--set", action="append", metavar="KEY=JSON")
    s.add_argument("--file")
    s.set_defaults(fn=cmd_brief)

    s = sub.add_parser("directions", help="naming directions: import scout output, show, pick, or add your own")
    s.add_argument("action", choices=("show", "import", "pick", "add"))
    s.add_argument("items", nargs="*", help="import: file | pick: ids or labels | add: 'label: idea'")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_directions)

    s = sub.add_parser("riff", help="add names or roots the user offered; roots spawn variants")
    s.add_argument("items", nargs="+")
    s.add_argument("--root", action="store_true", help="treat items as roots to build on, not finished names")
    s.add_argument("--note", help="what the user said about them")
    s.set_defaults(fn=cmd_riff)

    s = sub.add_parser("lexicon", help="import a lexicon JSON and rebuild fragments")
    s.add_argument("file")
    s.set_defaults(fn=cmd_lexicon)

    s = sub.add_parser("baseline", help="import cold-model baseline names")
    s.add_argument("files", nargs="+")
    s.set_defaults(fn=cmd_baseline)

    s = sub.add_parser("generate", help="run the code generation strategies")
    s.add_argument("-n", type=int)
    s.add_argument("--seed", type=int)
    s.add_argument("--no-filter", action="store_true")
    s.set_defaults(fn=cmd_generate)

    s = sub.add_parser("candidates", help="import agent-made candidates")
    s.add_argument("files", nargs="+")
    s.add_argument("--no-filter", action="store_true")
    s.set_defaults(fn=cmd_candidates)

    s = sub.add_parser("filter", help="filter new candidates")
    s.add_argument("--refilter", action="store_true", help="also re-check names filtered earlier (after rule changes)")
    s.set_defaults(fn=cmd_filter)

    s = sub.add_parser("regate", help="re-apply the slop cutoff to judged names (optionally set a new cutoff)")
    s.add_argument("--cutoff", type=float)
    s.add_argument("--rescore", action="store_true",
                   help="recompute code slop signals first (after brief, baseline or convergence changes)")
    s.set_defaults(fn=cmd_regate)

    s = sub.add_parser("batch", help="export or import agent batches")
    s.add_argument("action", choices=("export", "import", "pending"))
    s.add_argument("--stage", choices=batches.STAGES)
    s.add_argument("--size", type=int, default=0)
    s.add_argument("--limit", type=int)
    s.add_argument("--rejudge", action="store_true",
                   help="slop stage: send this round's agent names back to the judge (after prompt or brief changes)")
    s.add_argument("--second", action="store_true",
                   help="slop stage: export names near the cutoff (config slop_band) for a second, isolated judge; "
                        "the gate then uses the mean of both judge scores")
    s.add_argument("files", nargs="*")
    s.set_defaults(fn=cmd_batch)

    s = sub.add_parser("domains", help="verify domains for top candidates")
    s.add_argument("--top", type=int)
    s.add_argument("--ids", type=int, nargs="+")
    s.add_argument("--source", choices=("ranked", "judged"), default="ranked")
    s.add_argument("--check", nargs="+", metavar="DOMAIN", help="check raw domains, no project changes")
    s.add_argument("--workers", type=int, default=8)
    s.add_argument("--recheck", action="store_true")
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(fn=cmd_domains)

    s = sub.add_parser("screen", help="free early collision check: App Store titles and live .com for top names")
    s.add_argument("--top", type=int)
    s.set_defaults(fn=cmd_screen)

    s = sub.add_parser("rank", help="print the leaderboard")
    s.add_argument("--top", type=int, default=25)
    s.add_argument("--json", action="store_true")
    s.add_argument("--all", action="store_true", help="include earlier rounds (scored against older briefs)")
    s.set_defaults(fn=cmd_rank)

    s = sub.add_parser("review", help="write the review page")
    s.add_argument("--out")
    s.add_argument("--all", action="store_true", help="include earlier rounds")
    s.set_defaults(fn=cmd_review)

    s = sub.add_parser("feedback", help="apply feedback text (from the review page or chat)")
    s.add_argument("--text")
    s.add_argument("--file")
    s.set_defaults(fn=cmd_feedback)

    s = sub.add_parser("evolve", help="start the next round from feedback")
    s.add_argument("-n", type=int)
    s.add_argument("--no-filter", action="store_true")
    s.set_defaults(fn=cmd_evolve)

    s = sub.add_parser("show", help="full record for one candidate")
    s.add_argument("target")
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("status", help="project state and the suggested next step")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("stats", help="metrics by strategy")
    s.set_defaults(fn=cmd_stats)

    s = sub.add_parser("export", help="export candidates to .csv or .json")
    s.add_argument("out")
    s.add_argument("--status", default="scored,shortlisted,favorite")
    s.set_defaults(fn=cmd_export)

    s = sub.add_parser("testkit", help="write a test script for 3-5 finalists (phone, blind reaction, next-day recall)")
    s.add_argument("names", nargs="*", help="finalists (default: favorites and shortlist)")
    s.add_argument("--out")
    s.set_defaults(fn=cmd_testkit)

    s = sub.add_parser("projects", help="list projects")
    s.set_defaults(fn=cmd_projects)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "batch" and args.action == "export" and not args.stage:
        print("--stage is required for export")
        return 2
    try:
        return args.fn(args) or 0
    except (FileNotFoundError, FileExistsError, ValueError) as exc:
        print(f"error: {exc}")
        return 1
