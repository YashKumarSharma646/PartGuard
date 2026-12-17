"""Feature tests for clustering, canonical names, risk penalties and CSV safety.
Run: python -m unittest test_features -v"""
import csv
import hashlib
import json
import os
import tempfile
import unittest

import partguard as pg
import evaluate as ev


class TestClustering(unittest.TestCase):
    def test_unsafe_transitive_trap_engine(self):
        names = ["10mm torx screw", "Torx screw", "11mm torx screw"]
        an = pg.analyze(names)
        lab = {(i, j): d.label for i, j, d in an["results"]}
        self.assertEqual(lab[(0, 1)], pg.POSS)
        self.assertEqual(lab[(1, 2)], pg.POSS)
        self.assertEqual(lab[(0, 2)], pg.UNIQ)
        self.assertEqual(an["clusters"], [])          # possible duplicates never merge

    def test_unsafe_transitive_trap_forced_edges(self):
        fps = [pg.parse(x) for x in ["10mm torx screw", "Torx screw", "11mm torx screw"]]
        clusters, rejected = pg.cluster_records(fps, [(0, 1), (1, 2)], [(0, 2)])
        self.assertEqual(clusters, [])
        self.assertEqual(len(rejected), 2)

    def test_cannot_link_blocks_chain(self):
        # identical profiles but an explicit cannot-link: chain A-B, B-C must not place A with C
        fps = [pg.parse("10mm torx screw")] * 3
        clusters, rejected = pg.cluster_records(fps, [(0, 1), (1, 2)], [(0, 2)])
        self.assertEqual(clusters, [[0, 1]])
        self.assertIn("cannot-link", rejected[0][2])

    def test_conflicting_dimensions_inside_candidates(self):
        names = ["M8x30 hex bolt", "hex bolt M8 x 30", "M8x35 hex bolt", "hex bolt m8x35"]
        an = pg.analyze(names)
        groups = sorted(sorted(c["members"]) for c in an["clusters"])
        self.assertEqual(groups, [[0, 1], [2, 3]])

    def test_valid_multi_record_cluster(self):
        names = ["10mm torx screw", "TORX SCREW 10 MM", "torx screw 1cm", "screw torx 10mm",
                 "torx screw 10 mm/MM"]
        an = pg.analyze(names)
        self.assertEqual(len(an["clusters"]), 1)
        self.assertEqual(an["clusters"][0]["members"], [0, 1, 2, 3, 4])
        self.assertEqual(an["clusters"][0]["canonical_name"], "SCREW | TORX | 10 MM")

    def test_missing_spec_not_clustered(self):
        an = pg.analyze(["B/T top cover", "Top cover", "hex bolt M8x30 8.8", "hex bolt M8x30"])
        self.assertEqual(an["clusters"], [])
        self.assertTrue(all(d.label != pg.DUP for _, _, d in an["results"]))


class TestCanonical(unittest.TestCase):
    def test_canonical_examples(self):
        self.assertEqual(pg.canonical_name(pg.parse("Hex Bolt M8 x 30 Gr 8.8 ZP"))[0],
                         "BOLT | HEX HEAD | M8X30 | GR 8.8 | ZINC PLATED")
        self.assertEqual(pg.canonical_name(pg.parse("1500 W motor"))[0], "MOTOR | 1500 W")

    def test_canonical_refuses_uncertain(self):
        for x in ["1/4 in hex bolt", "assorted screws", "misc parts", "O-ring 10-20mm"]:
            self.assertIsNone(pg.canonical_name(pg.parse(x))[0], x)

    def test_canonical_never_invents(self):
        name = pg.canonical_name(pg.parse("torx screw"))[0]
        self.assertEqual(name, "SCREW | TORX")      # no length invented

    def test_unit_conversion_consistency(self):
        groups = [["10mm torx screw", "1 cm torx screw", "0.01 m torx screw"],
                  ["1.5 kW motor", "1500 W motor", "1500W motor"],
                  ["10 A fuse", "10000 mA fuse"], ["red paint 1 l", "red paint 1000 ml"]]
        for g in groups:
            names = {pg.canonical_name(pg.parse(x))[0] for x in g}
            self.assertEqual(len(names), 1, g)
            for x in g[1:]:
                self.assertEqual(pg.compare(g[0], x).label, pg.DUP, (g[0], x))


class TestRisk(unittest.TestCase):
    def test_penalty_calculation(self):
        L = pg.LABELS
        m = {e: {a: 0 for a in L} for e in L}
        m[pg.DUP][pg.DUP] = 10; m[pg.DUP][pg.UNIQ] = 2      # 2*5 = 10
        m[pg.UNIQ][pg.DUP] = 1                              # 1*100 = 100
        m[pg.POSS][pg.UNIQ] = 3                             # 3*2 = 6
        r = ev.risk_metrics(m, ev.DEFAULT_PENALTIES)
        self.assertEqual(r["total_penalty"], 116)
        self.assertEqual(r["n"], 16)
        self.assertAlmostEqual(r["avg_penalty"], 116 / 16, places=3)
        self.assertEqual(r["unsafe_duplicates"], 1)
        self.assertAlmostEqual(r["duplicate_precision"], 10 / 11, places=3)

    def test_custom_penalties(self):
        L = pg.LABELS
        m = {e: {a: 1 for a in L} for e in L}
        pen = {e: {a: 2 for a in L} for e in L}
        self.assertEqual(ev.risk_metrics(m, pen)["total_penalty"], 18)


class TestCsvSafety(unittest.TestCase):
    def test_export_and_input_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "master.csv")
            with open(src, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh); w.writerow(["id", "name"])
                for i, x in enumerate(["10mm torx screw", "torx screw 10 mm/MM", "11mm torx screw",
                                       "Torx screw"]):
                    w.writerow([i, x])
            before = hashlib.sha256(open(src, "rb").read()).hexdigest()
            out, cl = os.path.join(d, "review.csv"), os.path.join(d, "clusters.csv")
            pg.scan(src, out, clusters_path=cl)
            self.assertEqual(before, hashlib.sha256(open(src, "rb").read()).hexdigest())
            rows = list(csv.DictReader(open(out, encoding="utf-8")))
            self.assertEqual(list(rows[0]), ["row_a", "row_b", "name_a", "name_b", "label", "similarity", "reason"])
            crow = list(csv.DictReader(open(cl, encoding="utf-8")))
            members = [r for r in crow if r["cluster_id"].startswith("C")]
            self.assertEqual({r["row"] for r in members}, {"1", "2"})
            with self.assertRaises(SystemExit):
                pg.scan(src, src)
            with self.assertRaises(SystemExit):
                pg.scan(src, out, clusters_path=src)


class TestReviewGuard(unittest.TestCase):
    def test_approval_cannot_override_conflict(self):
        import web3d
        with tempfile.TemporaryDirectory() as d:
            web3d.REVIEW_FILE = os.path.join(d, "r.json")
            ok, msg = web3d.record_review("L/T top cover", "B/T top cover", "approve")
            self.assertFalse(ok); self.assertIn("conflict", msg)
            ok, _ = web3d.record_review("B/T top cover", "Top cover", "approve")
            self.assertTrue(ok)
            self.assertEqual(len(json.load(open(web3d.REVIEW_FILE))), 1)


if __name__ == "__main__":
    unittest.main()
