#!/usr/bin/env python3
"""PartGuard evaluation: labelled test pairs + reproducible 40,000-entry synthetic benchmark.

Outputs: test_results.csv, benchmark.json, sample_materials.csv, sample_review.csv
Usage:  python evaluate.py            (tests + benchmark + samples)
        python evaluate.py --tests    (tests only)
"""
import csv
import json
import random
import sys
import time

import partguard as pg

LABELS = pg.LABELS


# Illustrative business-risk weights (NOT monetary). penalty[actual][predicted]. Override with
# --penalties my_penalties.json (same nested shape) or edit penalties.json.
DEFAULT_PENALTIES = {
    pg.DUP: {pg.DUP: 0, pg.POSS: 1, pg.UNIQ: 5},
    pg.POSS: {pg.DUP: 50, pg.POSS: 0, pg.UNIQ: 2},
    pg.UNIQ: {pg.DUP: 100, pg.POSS: 1, pg.UNIQ: 0},
}


def load_penalties(path=None):
    if path:
        with open(path, encoding="utf-8") as fh:
            p = json.load(fh)
        for e in LABELS:
            for a in LABELS:
                float(p[e][a])  # validate shape
        return p
    return DEFAULT_PENALTIES


def risk_metrics(matrix, penalties):
    """Per-class precision/recall/F1, accuracy, duplicate precision, unsafe count and risk penalty,
    all computed from a confusion matrix matrix[expected][actual]."""
    n = sum(matrix[e][a] for e in LABELS for a in LABELS)
    correct = sum(matrix[l][l] for l in LABELS)
    per = {}
    for l in LABELS:
        tp = matrix[l][l]
        pred = sum(matrix[e][l] for e in LABELS)
        act = sum(matrix[l][a] for a in LABELS)
        p = tp / pred if pred else 0.0
        r = tp / act if act else 0.0
        per[l] = {"precision": round(p, 4), "recall": round(r, 4),
                  "f1": round(2 * p * r / (p + r), 4) if p + r else 0.0, "support": act, "predicted": pred}
    unsafe = sum(matrix[e][pg.DUP] for e in LABELS if e != pg.DUP)
    penalty = sum(matrix[e][a] * penalties[e][a] for e in LABELS for a in LABELS)
    return {"n": n, "correct": correct, "accuracy": round(correct / n, 4) if n else 0.0, "per_class": per,
            "duplicate_precision": per[pg.DUP]["precision"], "unsafe_duplicates": unsafe,
            "total_penalty": penalty, "avg_penalty": round(penalty / n, 4) if n else 0.0,
            "matrix": matrix, "penalties": penalties}


def run_tests(path="test_pairs.csv", out="test_results.csv", penalties=None):
    penalties = penalties or DEFAULT_PENALTIES
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    matrix = {e: {a: 0 for a in LABELS} for e in LABELS}
    results = []
    for r in rows:
        d = pg.compare(r["name_a"], r["name_b"])
        ok = d.label == r["expected"]
        matrix[r["expected"]][d.label] += 1
        results.append({"id": r["id"], "category": r["category"], "name_a": r["name_a"], "name_b": r["name_b"],
                        "expected": r["expected"], "actual": d.label, "correct": ok,
                        "similarity": d.similarity, "reason": d.reason})
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(results[0]))
        w.writeheader(); w.writerows(results)
    n = len(results); correct = sum(r["correct"] for r in results)
    pred_dup = sum(matrix[e][pg.DUP] for e in LABELS)
    unsafe = sum(matrix[e][pg.DUP] for e in LABELS if e != pg.DUP)
    print(f"\n=== TEST PAIRS ({n}) ===")
    print(f"{'expected \\ actual':<22}" + "".join(f"{a:>20}" for a in LABELS))
    for e in LABELS:
        print(f"{e:<22}" + "".join(f"{matrix[e][a]:>20}" for a in LABELS))
    print(f"accuracy: {correct}/{n} = {correct / n:.3f}")
    print(f"duplicate precision: {(pred_dup - unsafe)}/{pred_dup} = "
          f"{(pred_dup - unsafe) / pred_dup if pred_dup else 0:.3f}")
    print(f"UNSAFE duplicate predictions (predicted duplicate, expected otherwise): {unsafe}")
    for r in results:
        if not r["correct"]:
            print(f"  MISS #{r['id']} [{r['category']}] '{r['name_a']}' vs '{r['name_b']}': "
                  f"expected {r['expected']}, got {r['actual']} -- {r['reason']}")
    m = risk_metrics(matrix, penalties)
    print("\nper-class            precision   recall       f1  support")
    for l in LABELS:
        c = m["per_class"][l]
        print(f"{l:<20}{c['precision']:>10.3f}{c['recall']:>9.3f}{c['f1']:>9.3f}{c['support']:>9}")
    print(f"risk-weighted penalty: total {m['total_penalty']}, average per pair {m['avg_penalty']}"
          f"  (illustrative weights, not money)")
    m["tests"] = results
    with open("evaluation_summary.json", "w", encoding="utf-8") as fh:
        json.dump(m, fh, indent=2, default=str)
    return m


# ----------------------------------------------------------------------------- synthetic data
FAMS = ["screw", "bolt", "nut", "washer", "bearing", "cover", "gasket", "seal", "valve", "pump",
        "cable", "hose", "filter", "fuse", "relay", "sensor", "spring", "pin", "bracket", "plate"]
MATS = ["steel", "stainless steel", "brass", "aluminium", "nylon", "copper", "bronze", "rubber"]
FINS = ["", "", "zinc plated", "galvanized", "black oxide", "anodized"]
VARS = ["", "", "", "", "L/T", "B/T", "LH", "RH", "front", "rear"]
SIZES = [2, 3, 4, 5, 6, 8, 10, 12, 14, 16, 18, 20, 22, 25, 28, 30, 32, 35, 40, 45, 50, 55, 60, 65, 70,
         75, 80, 90, 100, 110, 120, 130, 140, 150, 160, 180, 200, 220, 250, 300]


def synth(seed=42, n_total=40_000, n_dup=200, n_poss=200):
    rng = random.Random(seed)
    base = []
    for i in range(n_total - n_dup - n_poss):
        e = {"var": rng.choice(VARS), "mat": rng.choice(MATS), "fam": rng.choice(FAMS),
             "size": rng.choice(SIZES), "fin": rng.choice(FINS),
             "code": f"PN-{100000 + i}" if rng.random() < 0.5 else ""}
        base.append(e)

    def render(e, size_txt=None, code_txt=None):
        parts = [e["var"], e["mat"], e["fam"], size_txt or f"{e['size']}mm", e["fin"],
                 code_txt if code_txt is not None else e["code"]]
        return " ".join(p for p in parts if p)

    names = [render(e) for e in base]
    seeded = []
    for _ in range(n_dup):                       # normalized duplicates (same identity, different spelling)
        i = rng.randrange(len(base)); e = base[i]
        style = rng.randrange(4)
        if style == 0:
            t = render(e).upper()
        elif style == 1:
            t = render(e, size_txt=f"{e['size']} mm/MM")
        elif style == 2 and e["size"] % 10 == 0:
            t = render(e, size_txt=f"{e['size'] // 10} cm")
        else:                                     # typed-attribute reorder + code reformat
            code = e["code"].replace("-", " ") if e["code"] else ""
            t = " ".join(p for p in [f"{e['size']}mm", e["fin"], e["var"], e["mat"], e["fam"], code] if p)
        names.append(t); seeded.append((i, len(names) - 1, pg.DUP))
    for _ in range(n_poss):                      # possible duplicates (missing info / typo)
        while True:
            i = rng.randrange(len(base)); e = base[i]
            style = rng.randrange(3)
            if style == 0 and e["var"]:
                t = render(dict(e, var="")); break
            if style == 1 and len(e["fam"]) >= 5:
                f = e["fam"]; k = rng.randrange(1, len(f) - 2)
                t = render(dict(e, fam=f[:k] + f[k + 1] + f[k] + f[k + 2:])); break
            if style == 2 and e["fin"]:
                t = render(dict(e, fin="")); break
        names.append(t); seeded.append((i, len(names) - 1, pg.POSS))
    return names, seeded


def benchmark(cap=100):
    names, seeded = synth()
    n = len(names)
    all_pairs = n * (n - 1) // 2
    an = pg.analyze(names, cap)
    stats = an["stats"]
    labels = {(i, j): d.label for i, j, d in an["results"]}
    pairs, counts, t_parse, t_cmp = labels, stats["assessed_counts"], stats["parse_seconds"], stats["compare_seconds"]
    # cluster safety audit: no confirmed cluster may contain a vetoed (hard-conflict) pair
    root = {m: c["cluster_id"] for c in an["clusters"] for m in c["members"]}
    veto_inside = sum(1 for i, j, d in an["results"] if d.reason.startswith("VETO")
                      and i in root and root.get(i) == root.get(j))
    seed_stats = {}
    for kind in (pg.DUP, pg.POSS):
        s = [(i, j) for i, j, k in seeded if k == kind]
        retrieved = [p for p in s if p in labels]
        correct = [p for p in retrieved if labels[p] == kind]
        unsafe = [p for p in retrieved if labels[p] == pg.DUP and kind != pg.DUP]
        seed_stats[kind] = {"seeded": len(s), "retrieved": len(retrieved), "labelled_as_seeded": len(correct),
                            "labelled_duplicate_unsafely": len(unsafe)}
    out = {
        "scope": "SYNTHETIC workload only (seed=42). Not a measurement of real-world accuracy.",
        "entries": n, "all_pairs": all_pairs, "candidate_pairs": len(pairs),
        "reduction_percent": round(100 * (1 - len(pairs) / all_pairs), 4),
        "bucket_cap": cap, "skipped_blocks": stats["skipped_blocks"],
        "skipped_block_examples": stats["skipped_block_examples"],
        "exact_signature_blocks_star_edges": stats["exact_signature_blocks"],
        "parse_seconds": round(t_parse, 3), "blocking_seconds": stats["blocking_seconds"],
        "comparison_seconds": round(t_cmp, 3), "cluster_seconds": stats["cluster_seconds"],
        "candidate_label_counts": counts,
        "duplicate_clusters": len(an["clusters"]),
        "largest_cluster": max((len(c["members"]) for c in an["clusters"]), default=0),
        "clusters_with_canonical_name": sum(1 for c in an["clusters"] if c["canonical_name"]),
        "rejected_merges": len(an["rejected"]),
        "vetoed_pairs_inside_a_cluster": veto_inside,
        "seeded_pairs": seed_stats,
        "note": "Pairs not retrieved by blocking were not assessed; they are NOT counted as unique.",
    }
    with open("benchmark.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2)
    print("\n=== SYNTHETIC BENCHMARK (40,000 entries) ===")
    print(json.dumps({k: v for k, v in out.items() if k != "skipped_block_examples"}, indent=2))
    return names


def samples(names):
    traps = ["10mm torx screw", "torx screw 10 mm/MM", "11mm torx screw", "B/T top cover", "Top cover",
             "L/T top cover", "Hex Bolt M8 x 30 Gr 8.8 ZP", "hex bolt m8x30 8.8 zinc plated",
             "hex bolt M8x30 10.9", "bearing 6204-2RS", "6204-2RS brg", "bearing 6205-2RS", "1.5 kW motor",
             "1500 W motor", "12mm torx scerw", "12mm torx screw", "1/4 in hex bolt", "1/2 in hex bolt"]
    rng = random.Random(7)
    rows = traps + rng.sample(names[:39_600], 150) + names[39_600:39_640] + names[39_800:39_840]
    with open("sample_materials.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh); w.writerow(["material_id", "name"])
        for k, x in enumerate(rows, 1):
            w.writerow([f"MAT{k:05d}", x])
    st = pg.scan("sample_materials.csv", "sample_review.csv", clusters_path="sample_clusters.csv")
    print(f"\nsample scan: {st['rows']} rows, {st['candidate_pairs']} candidates of {st['all_pairs']}, "
          f"labels {st['assessed_counts']}, review rows written {st['written_rows']}, "
          f"clusters {st['clusters']}, rejected merges {st['rejected_merges']}")


def trap_demo():
    print("\n=== TRANSITIVE CLUSTERING TRAP ===")
    names = ["10mm torx screw", "Torx screw", "11mm torx screw"]
    an = pg.analyze(names)
    for i, j, d in an["results"]:
        print(f"  {names[i]!r} vs {names[j]!r}: {d.label}")
    print(f"  clusters from engine edges: {an['clusters']}")
    fps = [pg.parse(x) for x in names]
    cl, rej = pg.cluster_records(fps, [(0, 1), (1, 2)], [(0, 2)])     # adversarial: force bad edges
    print(f"  forced edges A-B, B-C -> clusters {cl}; rejected: {[r[2] for r in rej]}")


if __name__ == "__main__":
    pen = load_penalties(sys.argv[sys.argv.index("--penalties") + 1]) if "--penalties" in sys.argv else None
    run_tests(penalties=pen)
    trap_demo()
    if "--tests" not in sys.argv:
        names = benchmark()
        samples(names)
