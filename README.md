# PartGuard — "One screw, five names"

PartGuard is a prototype that finds redundant records in a material master without risking false merges. It explains every decision, groups confirmed duplicates while refusing merges that would join conflicting parts, suggests a standard name for each group, and scores its own mistakes by how much operational damage they would do.

It needs Python 3.10+ and the standard library only. It uses no LLM, embeddings, database or network. Nothing in PartGuard modifies the material master or merges inventory.

Every pair gets exactly one label: **duplicate**, **possible duplicate** or **unique**. Each label comes with the typed attributes it was based on, a descriptive similarity score (not a probability) and a reason a person can read.

## Run it
```
python partguard.py compare "10mm torx screw" "torx screw 10 mm/MM"   # label, reason, canonical name if duplicate
python partguard.py parse   "Hex Bolt M8 x 30 Gr 8.8 ZP"               # typed fingerprint
python partguard.py name    "hex bolt m8x30 gr 8.8 zp"                 # standardized name preview
python partguard.py scan sample_materials.csv review.csv --clusters clusters.csv [--cap 100] [--all]
python evaluate.py                       # 82 labelled pairs, risk metrics, trap demo, 40k benchmark, samples
python evaluate.py --tests               # labelled pairs only
python evaluate.py --penalties my.json   # custom penalty matrix: {"duplicate": {"duplicate": 0, ...}, ...}
python -m unittest test_features -v      # 14 feature tests (clustering, naming, risk, CSV safety, review guard)
python web3d.py [port] [--no-browser]    # dashboard at http://127.0.0.1:8765
python demo.py                           # simple Tkinter pair checker (CLI fallback without a display)
```
`scan` refuses to write any output over its input. The input file is verified unchanged by a SHA-256 test.

## Pair engine
1. **Normalize.** NFKC, lower-case and whitespace cleanup. Repeated units are collapsed (`mm/MM` becomes `mm`). Only aliases on a fixed, controlled list are expanded (`ZP`, `SS`, `brg`, …). Any abbreviation not on the list stays as written and is compared literally.
2. **Fingerprint.** Each name is parsed with `re` and `Decimal` into typed fields:
   - family
   - variant/position (`B/T`, `LH`, `top`)
   - drive, head, material, finish, colour
   - ordered dimensions (`10x20mm`, `m8x30`), which are never reordered
   - thread
   - grade
   - part codes
   - quantities by dimension. Only exact conversions are applied: cm and m to mm, kW to W, kV to V, mA to A, kg to g, l to ml.
   
   Inch and mm values are kept separate. So are bar and psi. Fractions, ranges, bare numbers and vague words are kept and flagged as uncertain.
3. **Hard veto.** If both names state a comparable attribute and the values conflict, the pair is `unique`. Similarity is never consulted for that decision.
4. **Duplicate** requires all of the following:
   - every typed attribute is identical after normalization
   - no uncertainty flags
   - the free-text words are in the same order (typed tokens may be reordered)
   - sufficient identity evidence: a family plus an explicit spec, or a matching part code
5. **Possible duplicate** covers pairs with no conflict that have:
   - an attribute missing on one side
   - an uncertain spec
   - a spelling variant
   - differing words
   
   Jaccard and SequenceMatcher only send pairs to review.
6. **Blocking.** Each name is parsed once, then entered into inverted indexes on these keys: exact signature, code, `core`, `attr`, `spec`, significant words, and deletion typo keys. Candidate pairs are deduplicated. Generic buckets larger than `--cap` are skipped and reported. Exact blocks use star edges. **Pairs that blocking does not retrieve are unassessed, not unique.**

## 1. Conflict-aware duplicate clustering
`ConstrainedDSU` in `partguard.py` is a Union-Find in which every cluster root carries:
- the cluster's combined specification profile (every typed field plus unit-normalized quantities)
- the cannot-link constraints of its members. These come from every assessed pair that received a hard-conflict veto.

The merge rules:
- Only confirmed **duplicate** edges trigger a merge. Possible duplicates are never passed to the clusterer and stay in the review list.
- Before two clusters merge, their combined profiles are validated. The merge is rejected, with a recorded reason, if a field has different values, if a field appears in only one cluster, or if any member of one cluster has a vetoed conflict with any member of the other.
- Transitivity is therefore not assumed. In the trap case (`10mm torx screw`, `Torx screw`, `11mm torx screw`), the engine labels A–B and B–C as possible duplicates and A–C as unique, so no cluster forms. If someone forces duplicate edges A–B and B–C, both merges are rejected (`unequal specification coverage: q:length_mm`). If A, B and C are identical but A–C is cannot-linked, only A–B merges.
- Clusters are exported with `--clusters` and from the dashboard. The CSV has these columns: `cluster_id, row, name, canonical_name, cluster_size, specification, note`. Rejected merges are listed as `REJECTED_MERGE` rows with their reasons.

## 2. Canonical material names
`canonical_name()` builds a name in a fixed order from explicit attributes only:
`FAMILY+DESCRIPTORS | VARIANT | DRIVE | HEAD | MATERIAL | THREAD/DIMS | QUANTITIES | GR grade | NO numbers | FINISH | COLOUR | PN code`

For example, `10mm torx screw`, `TORX SCREW 10 MM`, `torx screw 1cm`, `screw torx 10mm` and `torx screw 10 mm/MM` form one cluster named **`SCREW | TORX | 10 MM`**. This is tested.

PartGuard never invents a missing attribute: `torx screw` becomes `SCREW | TORX` with no length. It returns **REVIEW REQUIRED** instead of a name when the record has any of these:
- uncertainty flags (fraction, range, vague word)
- no recognised family
- several values for one attribute

A cluster gets a name only if all its members share one specification signature. The CLI `name` command, the dashboard's compare tab and its "Standardized naming preview" box all show this preview for newly entered materials.

## 3. Risk-weighted evaluation
The penalty matrix is configurable through `--penalties file.json`. The defaults are illustrative business-risk weights, **not money**:

| Actual \ Predicted | Duplicate | Possible | Unique |
|---|---:|---:|---:|
| Duplicate | 0 | 1 | 5 |
| Possible duplicate | 50 | 0 | 2 |
| Unique | 100 | 1 | 0 |

`evaluate.py` computes all of the following from the executed test pairs and writes them to `evaluation_summary.json`:
- accuracy
- precision, recall and F1 for each class
- the confusion matrix
- duplicate precision
- the number of unsafe duplicate predictions
- total and average penalty

## 4. Dashboard (`web3d.py`, extends the earlier 3D UI)
The dashboard is a standard-library HTTP server serving one page with no external assets. The floating wireframe parts in the background change colour with the last verdict: green for duplicate, amber for possible duplicate, red for unique or conflict. It has five tabs:

- **Overview:** records, confirmed duplicate pairs, possible pairs, clusters, rejected merges, unsafe predictions on the labelled tests, comparison reduction and processing time. It also shows benchmark tiles for the 40k run.
- **Compare:** two inputs and a verdict. A side-by-side attribute table marks each field as match (green), conflict (red) or partial/one-side (amber). The tab shows the similarity, the reason and the canonical name. Preset buttons cover the 4 required cases, both trap pairs and other traps. It also has the naming preview.
- **Bulk analysis:** upload a CSV (a copy is held in memory), or load `sample_materials.csv`, the transitive trap or the 5-name canonical example. It shows clusters with members and canonical names, rejected merges, and possible duplicates with Approve/Reject buttons. Clusters and review results can be exported as CSV.
- **Human review:** decisions are stored in `review_decisions.json` and only record intent; nothing is merged. **An approval of a pair with an explicit specification conflict is refused.** The message says the source data must be corrected and revalidated.
- **Evaluation:** a confusion-matrix heatmap, metrics for each class, the penalty matrix with total and average, brute-force against candidate comparison bars (log scale), and all test cases with expected and predicted labels. Misses are highlighted.

## Results (actual runs on 2026-12-17)

### Labelled test pairs (`python evaluate.py`, 82 pairs)

| expected \ actual | duplicate | possible | unique |
|---|---|---|---|
| duplicate | 24 | 1 | 0 |
| possible duplicate | 0 | 23 | 0 |
| unique | 0 | 0 | 34 |

| Class | Precision | Recall | F1 |
|---|---|---|---|
| Duplicate | 1.000 | 0.960 | 0.980 |
| Possible duplicate | 0.958 | 1.000 | 0.979 |
| Unique | 1.000 | 1.000 | 1.000 |

- Accuracy: 0.988.
- Unsafe duplicate predictions: **0**.
- Risk penalty: **1 in total, 0.0122 per pair**.
- The single miss (`500 ml bottle cleaner` vs `0.5 l bottle cleaner`, labelled possible because the family is unknown) costs 1 point.

### Feature tests
`python -m unittest test_features` ran 14 tests and all passed. They cover:
- the transitive trap (engine and forced edges)
- cannot-link chains
- conflicting dimensions inside candidates
- a valid five-record cluster
- missing specifications
- canonical names, including refusals and no invention
- unit-conversion consistency
- the penalty arithmetic
- CSV export with input preservation
- refusal of an approval that would override a conflict

### Synthetic 40k benchmark (`benchmark.json`, seed 42)
This is synthetic only and is **not** real-world accuracy.

| Metric | Result |
|---|---|
| Candidate pairs | 659,287 of 799,980,000 (99.92% reduction) |
| Skipped blocks | 107 |
| Parse time | 3.8 s |
| Blocking time | 0.9 s |
| Comparison time | 26.2 s |
| Clustering time | 0.8 s |
| Duplicate clusters | 1,470 (largest has 5 members, all named) |
| Vetoed pairs inside a cluster | 0 |
| Seeded duplicates retrieved | 200/200, all labelled correctly |
| Seeded possible duplicates retrieved | 200/200, all labelled correctly, 0 labelled duplicate |

## Limitations
- The vocabularies are small and hand-written. An unknown family prevents automatic duplicate and sends the pair to review.
- The synthetic generator shares the parser's vocabulary, so recall on synthetic data is optimistic. No real plant data was tested.
- On the 40k run the merge guard rejected nothing: confirmed duplicates already require identical specifications. The guard is defence in depth. Unit tests show it firing on forced edges and on cannot-link chains.
- The review queue is large: about 43k possible duplicates on the synthetic set, mostly because a finish is missing on one side. The dashboard shows the 400 with the highest similarity, and the CSV export contains all of them. Prioritization is future work.
- Fractions and ranges are not parsed; they always go to review. Inches are never converted to mm. `M8x30` is kept literal.
- Comparison is single-threaded. The dashboard is a local prototype with no authentication, and review decisions are a flat JSON file.
