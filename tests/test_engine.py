"""Engine tests: heuristics, generation, filtering, slop signals, scoring math, batches, feedback and the CLI.
No network. Run: python -m unittest discover tests"""

import io
import json
import os
import random
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "skills" / "coinage" / "engine"))

from coinage import batches, filters, generate, morphology, phonetics, rank, review, rude, slop, store  # noqa: E402
from coinage import evolve as evo  # noqa: E402
from coinage.cli import main, next_step  # noqa: E402

BRIEF = {"title": "Test Studio", "product": "A budgeting app for freelance designers with uneven income.",
         "audience": "freelance designers", "impressions": ["crafted", "warm"],
         "literal_terms": ["budget", "money", "cash", "invoice"]}
LEXICON = [{"word": w, "category": c, "distance": d} for w, c, d in [
    ("thunder", "jargon", 1), ("gravel", "jargon", 2), ("lantern", "culture", 2), ("marrow", "far", 3),
    ("tremolo", "jargon", 2), ("hearth", "far", 3), ("bellows", "far", 3), ("quill", "adjacent", 2),
    ("ensemble", "core", 1), ("cue", "core", 1)]]


class TempHome(unittest.TestCase):
    """Each test gets its own COINAGE_HOME."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.old = os.environ.get("COINAGE_HOME")
        os.environ["COINAGE_HOME"] = self.tmp.name

    def tearDown(self):
        if self.old is None:
            os.environ.pop("COINAGE_HOME", None)
        else:
            os.environ["COINAGE_HOME"] = self.old
        self.tmp.cleanup()

    def make_project(self) -> store.Project:
        project = store.create_project("test", BRIEF)
        for w in LEXICON:
            project.conn.execute("INSERT INTO lexicon (word, category, distance) VALUES (?,?,?)",
                                 (w["word"], w["category"], w["distance"]))
        project.conn.commit()
        morphology.build_bank(project)
        return project


class PhoneticsTests(unittest.TestCase):
    def test_normalize_strips_accents_and_punctuation(self):
        self.assertEqual(phonetics.normalize("Café-Noir 2"), "cafenoir")

    def test_syllables(self):
        self.assertEqual(phonetics.syllabify("tallystick"), ["tal", "ly", "stick"])
        self.assertEqual(phonetics.syllabify("forge"), ["forge"])
        self.assertEqual(phonetics.syllable_count("lumino"), 3)

    def test_phonetic_key_groups_sound_alikes(self):
        self.assertEqual(phonetics.phon_key("Lumix"), phonetics.phon_key("Lumyx"))
        self.assertEqual(phonetics.phon_key("Fonix"), phonetics.phon_key("Phonix"))
        self.assertNotEqual(phonetics.phon_key("Kodak"), phonetics.phon_key("Slack"))

    def test_pronounceability_flags_clusters(self):
        self.assertEqual(phonetics.pronounceability("gravelbox")[0], 1.0)
        self.assertLess(phonetics.pronounceability("xqzt")[0], 0.6)
        self.assertLess(phonetics.pronounceability("brtkla")[0], 0.8)

    def test_similarity(self):
        self.assertGreater(phonetics.similarity("Lumino", "Lumeno"), 0.8)
        self.assertLess(phonetics.similarity("Tallystick", "Pennwright"), 0.4)


class GenerateTests(TempHome):
    def test_smooth_join_avoids_bad_seams(self):
        rng = random.Random(1)
        self.assertEqual(generate.smooth_join("lumi", "ara", rng), "lumara")
        self.assertEqual(generate.smooth_join("cor", "ring", rng), "coring")
        joined = generate.smooth_join("brakt", "strom", rng)
        self.assertGreater(phonetics.pronounceability(joined)[0], 0.5)

    def test_blend_uses_overlap(self):
        self.assertEqual(generate.blend("motel", "elegant"), "motelegant")
        self.assertIsNone(generate.blend("ab", "cd"))

    def test_generate_records_provenance(self):
        project = self.make_project()
        drafts = generate.generate(project, 300, seed=7)
        self.assertGreater(len(drafts), 200)
        strategies = {d.strategy for d in drafts}
        self.assertTrue({"recombination", "portmanteau", "compound"} <= strategies)
        self.assertTrue(all(d.sources for d in drafts))
        stats = generate.add_candidates(project, drafts)
        self.assertEqual(stats["added"] + stats["duplicates"], len(drafts))

    def test_generation_is_reproducible(self):
        project = self.make_project()
        a = [d.name for d in generate.generate(project, 100, seed=3)]
        b = [d.name for d in generate.generate(project, 100, seed=3)]
        self.assertEqual(a, b)


class SlopTests(unittest.TestCase):
    def test_overused_patterns_score_high(self):
        self.assertGreaterEqual(slop.code_signals("Scriptify", ["script"], [])[0], 40)
        self.assertGreaterEqual(slop.code_signals("Lumina", [], [])[0], 25)
        self.assertGreaterEqual(slop.code_signals("Calendly", [], [])[0], 20)

    def test_misspelled_real_word(self):
        points, reasons = slop.code_signals("Orchesdra", [], [], lexicon=["orchestra"])
        self.assertGreaterEqual(points, 30)
        self.assertIn("misspelled real word 'orchestra'", reasons)
        self.assertLess(slop.code_signals("Orchestra", [], [], lexicon=["orchestra"])[0], 30)

    def test_repeated_chunk(self):
        self.assertIn("repeated chunk", slop.code_signals("Hearthearth", [], [])[1])

    def test_clean_name_scores_low(self):
        self.assertLess(slop.code_signals("Tallystick", ["budget", "money"], [])[0], 15)

    def test_baseline_proximity(self):
        points, reasons = slop.code_signals("Budgetto", [], ["budgeto"])
        self.assertGreaterEqual(points, 60)
        self.assertTrue(any("baseline" in r for r in reasons))

    def test_final_slop_blend(self):
        self.assertEqual(slop.final_slop(None, 40), 40)
        self.assertEqual(slop.final_slop(10, 100), 100)
        self.assertEqual(slop.final_slop(2, 0), 20)
        self.assertEqual(slop.final_slop(9, 0), 90)


class FilterTests(TempHome):
    def test_filter_outcomes(self):
        project = self.make_project()
        project.conn.execute("INSERT INTO baseline (name, norm, source) VALUES ('BudgetAI', 'budgetai', 'cold-1')")
        names = ["Tallystick", "Tallysticke", "Xq", "Brtklmnop", "Shitake", "Budgetifyly", "BudgetAI", "Gravelo"]
        generate.add_candidates(project, [generate.Draft(n, "test", ["x"], generator="agent") for n in names])
        counts = filters.run(project)
        status = {r["name"]: (r["status"], r["filter_reason"]) for r in project.rows(
            "SELECT name, status, filter_reason FROM candidate")}
        self.assertEqual(status["Xq"][0], "filtered")
        self.assertEqual(status["Brtklmnop"][0], "filtered")
        self.assertIn("blocked", status["Shitake"][1])
        self.assertEqual(status["BudgetAI"][0], "slop")
        self.assertEqual(status["Tallystick"][0], "ready")
        self.assertEqual(status["Tallysticke"][0], "variant")
        self.assertEqual(sum(counts.values()), len(names))

    def test_rejected_family_is_filtered_next_round(self):
        project = self.make_project()
        generate.add_candidates(project, [generate.Draft("Gravelo", "test", ["x"], generator="agent")])
        filters.run(project)
        evo.apply_feedback(project, "reject Gravelo dislike")
        generate.add_candidates(project, [generate.Draft("Gravello", "test", ["x"], generator="agent")])
        filters.run(project)
        row = project.conn.execute("SELECT status FROM candidate WHERE norm = 'gravello'").fetchone()
        self.assertEqual(row["status"], "filtered")


class RudeWordTests(TempHome):
    def test_sound_alike_is_flagged(self):
        self.assertEqual(rude.assess("Pondage"), ("sounds like 'bondage'", ""))
        self.assertEqual(rude.assess("Ass")[0], "is 'ass'")

    def test_short_names_and_short_words_inside_names_pass(self):
        # Earlier, looser rules flagged these: Tick (dick), Tide (tit), Base (booze), Com (cum).
        for name in ["Tick", "Tide", "Base", "Com", "Assemble", "Classic", "Titan", "Cumulus", "Scunthorpe",
                     "Pottery", "Hoedown", "Sextant", "Passage"]:
            self.assertEqual(rude.assess(name), ("", ""), name)

    def test_prefix_suffix_and_contains_only_warn(self):
        self.assertEqual(rude.assess("Buttonly"), ("", "rude word: starts with 'butt'"))
        self.assertEqual(rude.assess("Rebutt"), ("", "rude word: ends with 'butt'"))
        self.assertEqual(rude.assess("Lopenisa"), ("", "rude word: contains 'penis'"))

    def test_filter_drops_sound_alike_and_keeps_warned_name(self):
        project = self.make_project()
        generate.add_candidates(project, [generate.Draft(n, "test", ["x"], generator="agent")
                                          for n in ["Pondage", "Thongwick", "Titan"]])
        filters.run(project)
        rows = {r["name"]: dict(r) for r in project.rows("SELECT name, status, filter_reason, warnings FROM candidate")}
        self.assertEqual((rows["Pondage"]["status"], rows["Pondage"]["filter_reason"]),
                         ("filtered", "sounds like 'bondage'"))
        self.assertEqual(rows["Thongwick"]["status"], "ready")
        self.assertEqual(rows["Thongwick"]["warnings"], "rude word: starts with 'thong'")
        self.assertEqual(rows["Titan"]["warnings"], "")

    def test_warning_reaches_review_and_critic_batch(self):
        project = self.make_project()
        generate.add_candidates(project, [generate.Draft("Thongwick", "test", ["x"], generator="agent")])
        filters.run(project)
        project.conn.execute("UPDATE candidate SET status = 'scored'")
        project.conn.commit()
        self.assertIn("starts with 'thong'", review.write(project).read_text(encoding="utf-8"))
        items = json.loads(batches.export(project, "critic")[0].read_text(encoding="utf-8"))["items"]
        self.assertEqual(items[0]["warnings"], "rude word: starts with 'thong'")

    def test_riff_brings_back_a_filtered_name(self):
        project = self.make_project()
        from coinage import directions as dirs
        generate.add_candidates(project, [generate.Draft("Pondage", "test", ["x"], generator="agent")])
        filters.run(project)
        dirs.add_riffs(project, ["Pondage"], "name", "I like it anyway")
        row = project.conn.execute("SELECT status, warnings FROM candidate WHERE norm = 'pondage'").fetchone()
        self.assertEqual(row["status"], "shortlisted")
        self.assertEqual(row["warnings"], "rude word: sounds like 'bondage'")


class RankTests(TempHome):
    def test_creative_total_uses_weights(self):
        self.assertEqual(rank.creative_total({k: 10 for k in store.DEFAULT_WEIGHTS}), 100.0)
        self.assertEqual(rank.creative_total({"memorability": 5}), 50.0)
        self.assertIsNone(rank.creative_total({}))

    def test_preference_follows_feedback(self):
        project = self.make_project()
        names = ["Gravelo", "Gravela", "Zentrix"]
        generate.add_candidates(project, [generate.Draft(n, "test", ["x"], generator="agent") for n in names])
        evo.apply_feedback(project, "favorite Gravelo")
        cands = [dict(r) for r in project.rows("SELECT id, norm, strategy FROM candidate")]
        prefs = rank.preference_scores(project, cands)
        by_name = {c["norm"]: prefs[c["id"]] for c in cands}
        self.assertGreater(by_name["gravela"], by_name["zentrix"])


class BatchTests(TempHome):
    def _ready_project(self):
        project = self.make_project()
        generate.add_candidates(project, generate.generate(project, 200, seed=5))
        filters.run(project)
        return project

    def test_slop_and_score_roundtrip_is_blind(self):
        project = self._ready_project()
        paths = batches.export(project, "slop", size=40, limit=60)
        self.assertEqual(len(paths), 2)
        for path in paths:
            data = json.loads(path.read_text())
            self.assertEqual(set(data["items"][0]), {"id", "name"})
            out = {"model": "test", "results": [{"id": i["id"], "slop": 2 if n % 3 else 9, "flags": []}
                                                for n, i in enumerate(data["items"])]}
            Path(data["write_results_to"]).write_text(json.dumps(out))
            batches.import_results(project, Path(data["write_results_to"]))
        counts = {r["status"]: r["n"] for r in project.rows(
            "SELECT status, COUNT(*) n FROM candidate GROUP BY status")}
        self.assertGreater(counts.get("judged", 0), 0)
        self.assertGreater(counts.get("slop", 0), 0)
        self.assertEqual(batches.pending(project), [])

        paths = batches.export(project, "score", size=100)
        data = json.loads(paths[0].read_text())
        self.assertIn("rubric", data)
        self.assertNotIn("strategy", json.dumps(data["items"]))
        out = {"results": [{"id": i["id"], **{c: 7 for c in batches.CRITERIA}} for i in data["items"]]}
        Path(data["write_results_to"]).write_text(json.dumps(out))
        batches.import_results(project, Path(data["write_results_to"]))
        board = rank.leaderboard(project)
        self.assertTrue(board)
        self.assertEqual(board[0]["creative"], 70.0)

    def test_export_skips_items_in_flight(self):
        project = self._ready_project()
        first = batches.export(project, "slop", size=500, limit=30)
        second = batches.export(project, "slop", size=500, limit=30)
        ids1 = {i["id"] for i in json.loads(first[0].read_text())["items"]}
        ids2 = {i["id"] for i in json.loads(second[0].read_text())["items"]}
        self.assertFalse(ids1 & ids2)

    def test_triage_culls_and_limits_slop_pool(self):
        project = self._ready_project()
        path = batches.export(project, "triage", size=50, limit=50)[0]
        data = json.loads(path.read_text())
        self.assertEqual(data["keep_max"], 6)
        keep = [i["id"] for i in data["items"]][:4]
        Path(data["write_results_to"]).write_text(json.dumps({"keep": keep + [999999]}))
        counts = batches.import_results(project, Path(data["write_results_to"]))
        self.assertEqual(counts["results"], 4)
        culled = project.conn.execute("SELECT COUNT(*) FROM candidate WHERE status = 'culled'").fetchone()[0]
        self.assertEqual(culled, 46)
        slop_ids = {r["id"] for r in batches.select(project, "slop", 500) if r["generator"] == "engine"}
        self.assertEqual(slop_ids, set(keep))

    def test_import_ignores_foreign_ids(self):
        project = self._ready_project()
        path = batches.export(project, "slop", size=10, limit=10)[0]
        data = json.loads(path.read_text())
        out = {"results": [{"id": 999999, "slop": 1}] + [{"id": i["id"], "slop": 1} for i in data["items"]]}
        Path(data["write_results_to"]).write_text(json.dumps(out))
        counts = batches.import_results(project, Path(data["write_results_to"]))
        self.assertEqual(counts["ignored"], 1)
        self.assertEqual(counts["results"], 10)


class SecondOpinionTests(TempHome):
    """Borderline names get a second, isolated judge; the gate uses the mean of the judge scores."""

    # First-pass judge score per name. Code points are zeroed, so final slop = judge * 10. Band is 55..75.
    FIRST = {"Gravelo": 2, "Hearthwick": 3, "Marrowen": 5, "Quillmere": 5.5, "Lanterna": 6, "Bellowen": 7,
             "Tremora": 7.5, "Cuewell": 8, "Thundra": 9}

    def _judged_project(self):
        project = self.make_project()
        generate.add_candidates(project, [generate.Draft(n, "test", ["x"], generator="agent") for n in self.FIRST])
        project.conn.execute("UPDATE candidate SET status = 'ready'")
        project.conn.commit()
        ids = {r["name"]: r["id"] for r in project.rows("SELECT id, name FROM candidate")}
        store.add_scores(project, "slop", [(i, "code", 0) for i in ids.values()])
        self._answer(project, batches.export(project, "slop", size=500)[0], self.FIRST)
        return project, ids

    def _answer(self, project, path, scores):
        data = json.loads(path.read_text())
        out = {"results": [{"id": i["id"], "slop": scores.get(i["name"], 5), "flags": []} for i in data["items"]]}
        Path(data["write_results_to"]).write_text(json.dumps(out))
        batches.import_results(project, Path(data["write_results_to"]))
        return data

    def _status(self, project):
        return {r["name"]: r["status"] for r in project.rows("SELECT name, status FROM candidate")}

    def test_band_selects_borderline_names(self):
        project, _ = self._judged_project()
        queue = {r["name"] for r in batches.second_opinion_queue(project)}
        self.assertEqual(queue, {"Quillmere", "Lanterna", "Bellowen", "Tremora"})

        project.set_config({"slop_band": [60, 70]})
        self.assertEqual({r["name"] for r in batches.second_opinion_queue(project)}, {"Lanterna", "Bellowen"})

    def test_second_opinion_batch_mixes_in_clear_names(self):
        project, _ = self._judged_project()
        paths = batches.export(project, "slop", second=True)
        self.assertEqual(len(paths), 1)
        data = json.loads(paths[0].read_text())
        self.assertTrue(data["batch"].startswith(store.SECOND_OPINION_PREFIX))
        self.assertEqual(data["stage"], "slop")
        self.assertEqual(set(data["items"][0]), {"id", "name"})
        names = {i["name"] for i in data["items"]}
        self.assertTrue({"Quillmere", "Lanterna", "Bellowen", "Tremora"} <= names)
        anchors = names - {"Quillmere", "Lanterna", "Bellowen", "Tremora"}
        self.assertTrue(anchors & {"Gravelo", "Hearthwick", "Marrowen"}, "needs a clear pass")
        self.assertTrue(anchors & {"Cuewell", "Thundra"}, "needs clear slop")
        # Names in flight are not exported twice.
        self.assertEqual(batches.export(project, "slop", second=True), [])

    def test_mean_of_two_judges_decides_the_gate(self):
        project, ids = self._judged_project()
        self.assertEqual(self._status(project)["Bellowen"], "slop")     # 7 -> 70
        self.assertEqual(self._status(project)["Lanterna"], "judged")   # 6 -> 60
        self.assertIn("--second", self._next_step())
        path = batches.export(project, "slop", second=True)[0]
        self._answer(project, path, {"Bellowen": 5, "Lanterna": 8, "Quillmere": 5.5, "Tremora": 7.5})
        scores = store.slop_scores(project)
        self.assertEqual(scores[ids["Bellowen"]]["opinions"], 2)
        self.assertEqual(scores[ids["Bellowen"]]["judge"], 6.0)
        self.assertEqual(scores[ids["Lanterna"]]["judge"], 7.0)
        status = self._status(project)
        self.assertEqual(status["Bellowen"], "judged")                  # mean 6 -> 60
        self.assertEqual(status["Lanterna"], "slop")                    # mean 7 -> 70
        self.assertEqual(batches.second_opinion_queue(project), [])
        self.assertNotIn("--second", self._next_step())

    def _next_step(self):
        project = store.open_project()
        if not project.rows("SELECT id FROM direction"):
            project.conn.execute("INSERT INTO direction (label, idea, source, status, round, created_at) "
                                 "VALUES ('d', 'idea', 'user', 'chosen', 1, '')")
            project.conn.commit()
        counts = {r["status"]: r["n"] for r in project.rows(
            "SELECT status, COUNT(*) AS n FROM candidate GROUP BY status")}
        try:
            return next_step(project, counts, lex=1, base=1, pend=[])
        finally:
            project.conn.close()

    def test_regate_uses_the_mean(self):
        project, ids = self._judged_project()
        store.add_scores(project, "slop", [(ids["Marrowen"], "judge", 7)], batch="slop2-r1-001")
        # Latest score alone (7) would give 70; the mean of 5 and 7 gives 60.
        self.assertEqual(batches.regate(project, cutoff=65), {"to_slop": 0, "to_judged": 0})
        self.assertEqual(self._status(project)["Marrowen"], "judged")
        batches.regate(project, cutoff=58)
        self.assertEqual(self._status(project)["Marrowen"], "slop")

    def test_rejudge_starts_a_new_set_of_opinions(self):
        project, ids = self._judged_project()
        cid = ids["Bellowen"]
        store.add_scores(project, "slop", [(cid, "judge", 5)], batch="slop2-r1-001")
        self.assertEqual(store.slop_scores(project)[cid]["opinions"], 2)
        store.add_scores(project, "slop", [(cid, "judge", 3)], batch="slop-r1-009")
        self.assertEqual(store.slop_scores(project)[cid], {"code": 0, "judge": 3, "opinions": 1})

    def test_cli_second_flag(self):
        self._judged_project()
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["batch", "export", "--stage", "slop", "--second"]), 0)
        self.assertIn("slop2-r1-001.json", buf.getvalue())
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["batch", "export", "--stage", "score", "--second"]), 1)


class FeedbackTests(TempHome):
    def test_parse_feedback(self):
        parsed = evo.parse_feedback("coinage-feedback\nfavorite 12 15\nreject 7 Gravelo too_literal: like a toy\n"
                                    "note 3: love it")
        self.assertEqual(parsed[0], ("favorite", ["12", "15"], "", ""))
        self.assertEqual(parsed[1], ("reject", ["7", "Gravelo"], "too_literal", "like a toy"))
        self.assertEqual(parsed[2], ("note", ["3"], "", "love it"))

    def test_unknown_action_raises(self):
        with self.assertRaises(ValueError):
            evo.parse_feedback("maybe 12")

    def test_evolve_keeps_exploration_share(self):
        project = self.make_project()
        generate.add_candidates(project, [generate.Draft("Gravelo", "test", ["gravel"], generator="agent")])
        evo.apply_feedback(project, "favorite Gravelo")
        drafts, stats = evo.evolve(project, 200)
        self.assertEqual(stats["round"], 2)
        self.assertEqual(stats["explore"], 50)
        self.assertTrue(any(d.strategy in ("mutation", "evolution") for d in drafts))
        self.assertTrue(any(1 in d.parents for d in drafts))


class ReviewAndCliTests(TempHome):
    def run_cli(self, *argv) -> str:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(list(argv))
        self.assertEqual(code, 0, buf.getvalue())
        return buf.getvalue()

    def test_cli_flow_without_network(self):
        tmp = Path(self.tmp.name)
        (tmp / "brief.json").write_text(json.dumps(BRIEF))
        (tmp / "lex.json").write_text(json.dumps({"words": LEXICON}))
        (tmp / "base.json").write_text(json.dumps({"source": "cold-1", "names": ["BudgetAI", "Budgetly"]}))
        (tmp / "gen.json").write_text(json.dumps({"generator": "agent:dictionary", "candidates": [
            {"name": "Tallystick", "strategy": "dictionary", "sources": ["tally stick"], "rationale": "r"}]}))
        self.run_cli("init", "--brief", str(tmp / "brief.json"))
        self.run_cli("baseline", str(tmp / "base.json"))
        self.run_cli("lexicon", str(tmp / "lex.json"))
        self.assertIn("coinage-scout", self.run_cli("status"))
        (tmp / "dirs.json").write_text(json.dumps({"directions": [
            {"label": "hand ledger", "idea": "old crafts of keeping accounts",
             "samples": [{"name": "Abacus Row", "why": "a street of counting houses"}, "Strongbox Company"]},
            {"label": "payday calm", "idea": "the feeling of a paid invoice", "samples": ["Rainy Day"]},
            {"label": "folk telling", "idea": "porch storytelling", "samples": ["Frontporch"]}]}))
        self.assertIn("3 new, 4 sample names", self.run_cli("directions", "import", str(tmp / "dirs.json")))
        self.assertIn("pick 2-3 directions", self.run_cli("status"))
        self.assertIn("chosen: hand ledger, payday calm", self.run_cli("directions", "pick", "1", "payday calm"))
        brief = store.open_project().brief()
        self.assertEqual([d["label"] for d in brief["directions"]], ["hand ledger", "payday calm"])
        self.assertIn("generated", self.run_cli("generate", "-n", "300"))
        self.assertIn("imported: 1 new", self.run_cli("candidates", str(tmp / "gen.json")))
        self.assertIn("next: 'batch export --stage triage'", self.run_cli("status"))
        self.run_cli("config", "--set", "budget.score=5")
        self.assertEqual(store.open_project().config()["budget"]["score"], 5)
        out = self.run_cli("batch", "export", "--stage", "slop", "--limit", "20")
        self.assertIn("batch file", out)
        self.run_cli("stats")

    def test_review_page_renders(self):
        project = self.make_project()
        generate.add_candidates(project, [generate.Draft("Gravelo", "test", ["x"], generator="agent")])
        project.conn.execute("UPDATE candidate SET status = 'scored'")
        project.conn.commit()
        path = review.write(project)
        text = path.read_text(encoding="utf-8")
        self.assertIn("Gravelo", text)
        self.assertNotIn("__DATA__", text)


if __name__ == "__main__":
    unittest.main()


class PackagingTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_copied_and_generated_files_are_in_sync(self):
        sys.path.insert(0, str(self.ROOT / "tools"))
        import sync_agents
        stale = [str(p) for p, text in sync_agents.wanted().items()
                 if not p.exists() or p.read_text(encoding="utf-8") != text]
        self.assertEqual(stale, [], "run python tools/sync_agents.py")
        self.assertEqual(sync_agents.extras(sync_agents.wanted()), [], "agent files with no source")

    def test_agent_frontmatter(self):
        folders = (self.ROOT / "plugin" / "skills" / "coinage" / "agent-prompts", self.ROOT / "plugin-lite" / "agents")
        for folder in folders:
            for path in folder.glob("*.md"):
                head = path.read_text(encoding="utf-8").split("---")[1]
                self.assertIn(f"name: {path.stem}", head)
                self.assertIn("description:", head)
                self.assertRegex(head, r"model: (haiku|sonnet|opus|inherit)")

    def test_lite_agents_named_in_skill_exist(self):
        lite = self.ROOT / "plugin-lite"
        skill = (lite / "skills" / "coinage-lite" / "SKILL.md").read_text(encoding="utf-8")
        named = set(re.findall(r"coinage-lite:([a-z-]+)", skill))
        self.assertEqual(named, {p.stem for p in (lite / "agents").glob("*.md")})

    def test_lite_meets_directory_file_rules(self):
        """Anthropic's directory takes only text, JSON and images from unverified organizations."""
        lite = self.ROOT / "plugin-lite"
        text_bytes = 0
        for path in (p for p in lite.rglob("*") if p.is_file()):
            rel = path.relative_to(lite).as_posix()
            self.assertTrue(path.suffix in (".md", ".json", ".svg") or rel == "LICENSE", f"file type: {rel}")
            self.assertNotIn(path.name.lower(), ("claude.md", "claude.local.md", "agents.md"), rel)
            if path.parent.name == "agents":
                self.assertEqual(path.parent, lite / "agents", f"second agents folder: {rel}")
            if path.parent.name == ".claude-plugin":
                self.assertEqual(rel, ".claude-plugin/plugin.json", rel)
            body = path.read_text(encoding="utf-8")
            self.assertFalse(body.startswith("#!"), rel)
            if path.suffix == ".svg":
                for banned in ("<script", "<style", "href", "<image", "<!doctype"):
                    self.assertNotIn(banned, body.lower(), rel)
            else:
                text_bytes += len(body.encode("utf-8"))
                self.assertIsNone(re.search(r"^!", body, re.M), f"shell line: {rel}")
                self.assertNotIn("@.", body, rel)
        self.assertLess(text_bytes, 500 * 1024)

    def test_lite_manifest_has_only_allowed_fields(self):
        manifest = json.loads((self.ROOT / "plugin-lite" / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        allowed = {"name", "displayName", "version", "description", "author", "license", "homepage", "repository",
                   "keywords", "icon", "documentationUrl", "supportUrl", "privacyPolicyUrl", "termsOfServiceUrl",
                   "categories", "tags"}
        self.assertEqual(set(manifest) - allowed, set())

    def test_lite_runs_no_code(self):
        lite = self.ROOT / "plugin-lite"
        for path in lite.rglob("*.md"):
            body = path.read_text(encoding="utf-8").lower()
            for banned in ("python ", "run.py", "$coinage", "bash", "npx ", "uvx ", "pip install"):
                self.assertNotIn(banned, body, f"{path.relative_to(lite)}: {banned}")


class ConvergenceTests(TempHome):
    def test_isolated_generators_agreeing_raises_slop(self):
        project = self.make_project()
        drafts = [generate.Draft("Onceupon", "metaphor", ["x"], generator=f"agent:{g}")
                  for g in ("metaphor", "dictionary", "evolve", "unconstrained")]
        stats = generate.add_candidates(project, drafts)
        self.assertEqual((stats["added"], stats["duplicates"]), (1, 3))
        self.assertEqual(filters.convergence_counts(project), {1: 4})
        filters.run(project)
        code = store.latest_scores(project, "slop")[1]["code"]
        self.assertEqual(code, 10)

    def test_engine_duplicates_do_not_count(self):
        project = self.make_project()
        generate.add_candidates(project, [generate.Draft("Gravelo", "x", ["x"]) for _ in range(3)])
        self.assertEqual(filters.convergence_counts(project), {})


class FavoritesGetMeasuredTests(TempHome):
    def test_user_coined_favorite_is_judged_and_scored_without_losing_status(self):
        project = self.make_project()
        generate.add_candidates(project, [generate.Draft("Tallywick", "user", ["tally"], generator="user")])
        filters.run(project)
        evo.apply_feedback(project, "favorite Tallywick")
        slop_rows = batches.select(project, "slop", 50)
        self.assertIn("Tallywick", [r["name"] for r in slop_rows])
        path = batches.export(project, "slop", size=50, limit=50)[0]
        data = json.loads(path.read_text())
        Path(data["write_results_to"]).write_text(json.dumps(
            {"results": [{"id": i["id"], "slop": 3} for i in data["items"]]}))
        batches.import_results(project, Path(data["write_results_to"]))
        self.assertIn("Tallywick", [r["name"] for r in batches.select(project, "score", 50)])
        path = batches.export(project, "score", size=50)[0]
        data = json.loads(path.read_text())
        Path(data["write_results_to"]).write_text(json.dumps(
            {"results": [{"id": i["id"], **{c: 8 for c in batches.CRITERIA}} for i in data["items"]]}))
        batches.import_results(project, Path(data["write_results_to"]))
        row = project.conn.execute("SELECT status FROM candidate WHERE norm = 'tallywick'").fetchone()
        self.assertEqual(row["status"], "favorite")
        board = {r["name"]: r for r in rank.leaderboard(project)}
        self.assertEqual(board["Tallywick"]["creative"], 80.0)


class DirectionsAndRiffsTests(TempHome):
    def test_scout_samples_become_measured_candidates_with_direction(self):
        project = self.make_project()
        from coinage import directions as dirs
        dirs.import_directions(project, {"directions": [
            {"label": "hand ledger", "idea": "old crafts", "samples": ["Abacus Row", "Tallywick"]}]})
        rows = {r["name"]: dict(r) for r in project.rows("SELECT name, direction, generator FROM candidate")}
        self.assertEqual(rows["Tallywick"]["direction"], "hand ledger")
        self.assertEqual(rows["Tallywick"]["generator"], "agent:scout")

    def test_pick_replaces_previous_choice_and_add_is_chosen(self):
        project = self.make_project()
        from coinage import directions as dirs
        dirs.import_directions(project, [{"label": "a", "idea": "x"}, {"label": "b", "idea": "y"},
                                         {"label": "c", "idea": "z"}])
        dirs.pick(project, ["a", "b"])
        dirs.pick(project, ["c"])
        self.assertEqual([d["label"] for d in dirs.list_directions(project, "chosen")], ["c"])
        dirs.add_direction(project, "my own", "user idea")
        self.assertEqual({d["label"] for d in project.brief()["directions"]}, {"c", "my own"})
        with self.assertRaises(ValueError):
            dirs.pick(project, ["nope"])

    def test_root_riff_builds_variants_that_skip_triage(self):
        project = self.make_project()
        from coinage import directions as dirs
        stats = dirs.add_riffs(project, ["tally"], "root", "likes tally sticks")
        self.assertGreater(stats["new_candidates"], 20)
        names = {r["norm"] for r in project.rows("SELECT norm FROM candidate WHERE strategy = 'riff'")}
        self.assertIn("tallywick", names)
        filters.run(project)
        slop_pool = {r["norm"] for r in batches.select(project, "slop", 500)}
        self.assertIn("tallywick", slop_pool)
        self.assertEqual(project.brief()["seeds"]["roots"], ["tally"])

    def test_name_riff_is_shortlisted_and_seeds_evolution(self):
        project = self.make_project()
        from coinage import directions as dirs
        dirs.add_riffs(project, ["Tallywick"], "name", "my coinage")
        row = project.conn.execute("SELECT status, generator FROM candidate WHERE norm = 'tallywick'").fetchone()
        self.assertEqual((row["status"], row["generator"]), ("shortlisted", "user"))
        self.assertIn("Tallywick", [s["name"] for s in evo.seeds(project)])

    def test_old_database_gets_new_columns(self):
        import sqlite3
        path = Path(self.tmp.name) / "old.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE candidate (id INTEGER PRIMARY KEY, name TEXT, norm TEXT UNIQUE, phon_key TEXT, "
                     "strategy TEXT, round INTEGER, generator TEXT, status TEXT, created_at TEXT)")
        conn.commit()
        conn.close()
        conn = store.connect(path)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(candidate)")}
        self.assertTrue({"direction", "slop_flags"} <= cols)
        conn.close()


class ScreenTests(TempHome):
    def test_title_matching(self):
        from coinage import screen
        self.assertEqual(screen.title_matches("Tallywick", "Tallywick: Expense Tracker"), "lead")
        self.assertEqual(screen.title_matches("Pennant", "Budget Planner: Pennant AI"), "contains")
        self.assertEqual(screen.title_matches("Nestegg", "Nest Egg: Savings Goals"), "lead")
        self.assertIsNone(screen.title_matches("Strongbox", "Money Box – Savings & Budget"))
        self.assertIsNone(screen.title_matches("Tallywick", "TallyVision"))

    def _scored_project(self, names):
        project = self.make_project()
        generate.add_candidates(project, [generate.Draft(n, "test", ["x"], generator="agent") for n in names])
        project.conn.execute("UPDATE candidate SET status = 'scored'")
        project.conn.commit()
        return project

    def test_screen_flow_sinks_taken_names_before_full_research(self):
        from unittest import mock
        from coinage import screen
        project = self._scored_project(["Pennant", "Tallywick", "Strongbox"])
        fake = {
            "Pennant": [{"kind": "app", "risk": "medium", "verified": True, "source_url": "u",
                        "finding": "App Store: 'Pennant: Budget Planner' (Finance, 1 ratings)"}],
            "Tallywick": [], "Strongbox": None,
        }
        with mock.patch.object(screen, "appstore_findings", side_effect=lambda n: fake[n]):
            counts = screen.run(project, limit=10)
        self.assertEqual((counts["names"], counts["app_hits"], counts["lookup_failed"]), (3, 1, 1))
        labels = {r["name"]: r["collision"] for r in rank.leaderboard(project)}
        self.assertEqual(labels, {"Pennant": "medium", "Tallywick": "none", "Strongbox": "unknown"})
        # Code facts go to the screener agent, which judges relevance.
        path = batches.export(project, "screen", size=10)[0]
        data = json.loads(path.read_text())
        by_name = {i["name"]: i for i in data["items"]}
        self.assertEqual(set(by_name), {"Pennant", "Tallywick", "Strongbox"})
        self.assertIn("Pennant: Budget Planner", by_name["Pennant"]["already_found"][0]["finding"])
        Path(data["write_results_to"]).write_text(json.dumps({"results": [
            {"id": by_name["Pennant"]["id"], "findings": [{"kind": "app", "finding": "budgeting app, same name",
                                                          "risk": "high", "verified": True}]},
            {"id": by_name["Strongbox"]["id"], "findings": [{"kind": "product", "finding": "Strongbox Savings app",
                                                           "risk": "medium", "verified": True}]},
            {"id": by_name["Tallywick"]["id"], "findings": []}]}))
        batches.import_results(project, Path(data["write_results_to"]))
        labels = {r["name"]: r["collision"] for r in rank.leaderboard(project)}
        self.assertEqual(labels, {"Pennant": "high", "Tallywick": "none", "Strongbox": "medium"})
        # Full research only goes to survivors (domains ignored here so availability does not filter).
        project.set_config({"domains": {"mode": "ignore"}})
        research = {r["name"] for r in batches.select(project, "research", 10)}
        self.assertEqual(research, {"Tallywick", "Strongbox"})

    def test_code_screen_never_says_high(self):
        from unittest import mock
        from coinage import screen
        payload = {"results": [{"trackName": "Armchair Commander", "userRatingCount": 5000,
                                "primaryGenreName": "Games", "sellerName": "x", "trackViewUrl": "u"}]}
        with mock.patch.object(screen, "_get_json", return_value=payload):
            f = screen.appstore_findings("Armchair")
        self.assertEqual(f[0]["risk"], "medium")
        self.assertIn("popular", f[0]["finding"])

    def test_full_research_supersedes_screen_but_high_always_stands(self):
        project = self._scored_project(["Alpha", "Beta"])
        ids = {r["name"]: r["id"] for r in project.rows("SELECT id, name FROM candidate")}
        rows = [(ids["Alpha"], "app", "x", "unknown", "quick"), (ids["Alpha"], "search", "x", "none", "full"),
                (ids["Beta"], "app", "x", "high", "quick"), (ids["Beta"], "search", "x", "none", "full")]
        project.conn.executemany("INSERT INTO research (candidate_id, kind, finding, risk, depth, created_at) "
                                 "VALUES (?,?,?,?,?, 'now')", rows)
        project.conn.commit()
        labels = rank.collision_labels(project)
        self.assertEqual((labels[ids["Alpha"]], labels[ids["Beta"]]), ("none", "high"))


class ScreenLabelTests(TempHome):
    def test_screen_none_does_not_erase_quick_finding(self):
        project = self.make_project()
        generate.add_candidates(project, [generate.Draft(n, "t", ["x"], generator="agent") for n in ("Pennant", "Strongbox")])
        ids = {r["name"]: r["id"] for r in project.rows("SELECT id, name FROM candidate")}
        rows = [(ids["Pennant"], "medium", "quick"), (ids["Pennant"], "none", "screen"),
                (ids["Strongbox"], "unknown", "quick"), (ids["Strongbox"], "low", "screen")]
        project.conn.executemany("INSERT INTO research (candidate_id, kind, finding, risk, depth, created_at) "
                                 "VALUES (?, 'app', 'x', ?, ?, 'now')", rows)
        project.conn.commit()
        labels = rank.collision_labels(project)
        self.assertEqual(labels[ids["Pennant"]], "medium")
        self.assertEqual(labels[ids["Strongbox"]], "low")   # failed quick lookup superseded by the screen


class JacksonAdditionsTests(TempHome):
    def test_default_weights_sum_to_100_and_include_timelessness(self):
        self.assertEqual(sum(store.DEFAULT_WEIGHTS.values()), 100)
        self.assertIn("timelessness", batches.CRITERIA)
        self.assertIn("timelessness", batches.RUBRIC)

    def test_positioning_reaches_judging_agents(self):
        brief = dict(BRIEF, positioning="For makers, [name] is a studio.", bar_test="It plans your month.")
        project = store.create_project("pos", brief)
        summary = batches.brief_summary(project)
        self.assertEqual(summary["positioning"], "For makers, [name] is a studio.")
        self.assertEqual(summary["bar_test"], "It plans your month.")

    def test_testkit_uses_favorites_and_positioning(self):
        from coinage import testkit
        brief = dict(BRIEF, positioning="For makers, [name] is a studio.", languages=["en-US", "es-MX"])
        project = store.create_project("kit", brief)
        generate.add_candidates(project, [generate.Draft(n, "t", ["x"], generator="user")
                                          for n in ("Tallywick", "Tallystick", "Pennant", "Other")])
        evo.apply_feedback(project, "favorite Tallywick\nshortlist Tallystick Pennant")
        text = testkit.build(project)
        self.assertIn("**Finalists:** Tallywick, Tallystick, Pennant", text)
        self.assertIn("For makers, X is a studio.", text)
        self.assertIn("Hi, I'm calling from Tallywick.", text)
        self.assertIn("es-MX", text)
        self.assertNotIn("Other", text.split("## Results")[1])
        self.assertNotIn("Test at least 3 names", text)

    def test_testkit_warns_on_fewer_than_three(self):
        from coinage import testkit
        project = self.make_project()
        text = testkit.build(project, ["Tallywick"])
        self.assertIn("Test at least 3 names", text)
