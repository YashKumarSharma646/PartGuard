#!/usr/bin/env python3
"""PartGuard - "One screw, five names".

Specification-aware, risk-sensitive material-name identity engine.
Standard library only. No LLM, embeddings, database or network.

Labels: "duplicate" | "possible duplicate" | "unique".
Policy: a false merge can stop production, a missed duplicate only wastes stock,
so explicit specification conflicts are hard vetoes and similarity is never
permission to merge - it only routes pairs to human review.
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import sys
import time
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from difflib import SequenceMatcher

DUP, POSS, UNIQ = "duplicate", "possible duplicate", "unique"
LABELS = (DUP, POSS, UNIQ)

# --------------------------------------------------------------------------- vocab
# unit -> (dimension, multiplier to canonical unit). Only safe, exact conversions.
UNITS = {
    "mm": ("length_mm", Decimal(1)), "cm": ("length_mm", Decimal(10)), "m": ("length_mm", Decimal(1000)),
    "in": ("length_in", Decimal(1)),          # inch kept separate: imperial parts are not metric parts
    "kw": ("power_w", Decimal(1000)), "w": ("power_w", Decimal(1)),
    "kv": ("voltage_v", Decimal(1000)), "v": ("voltage_v", Decimal(1)),
    "ma": ("current_a", Decimal("0.001")), "a": ("current_a", Decimal(1)),
    "kg": ("mass_g", Decimal(1000)), "g": ("mass_g", Decimal(1)),
    "l": ("volume_ml", Decimal(1000)), "ml": ("volume_ml", Decimal(1)),
    "bar": ("pressure_bar", Decimal(1)), "psi": ("pressure_psi", Decimal(1)),
    "rpm": ("speed_rpm", Decimal(1)), "khz": ("freq_hz", Decimal(1000)), "hz": ("freq_hz", Decimal(1)),
    "nm": ("torque_nm", Decimal(1)),
}
UNIT_RE = "|".join(sorted(UNITS, key=len, reverse=True))
INCOMPARABLE = [("length_mm", "length_in"), ("pressure_bar", "pressure_psi")]

# Controlled alias list (phrase -> canonical token). Order matters. Nothing outside
# this list is expanded: unknown abbreviations stay literal and are compared literally.
ALIASES = [
    ("p/n", "pn"), ("part number", "pn"), ("part no", "pn"),
    ("stainless steel", "stainless_steel"), ("s/s", "stainless_steel"), ("stainless", "stainless_steel"),
    ("inox", "stainless_steel"), ("ss", "stainless_steel"), ("cast iron", "cast_iron"),
    ("zinc plated", "zinc_plated"), ("zinc-plated", "zinc_plated"), ("bzp", "zinc_plated"), ("zp", "zinc_plated"),
    ("galvanised", "galvanized"), ("galv", "galvanized"), ("black oxide", "black_oxide"),
    ("blk oxide", "black_oxide"), ("anodised", "anodized"), ("chrome plated", "chrome_plated"),
    ("nickel plated", "nickel_plated"),
    ("socket head cap", "hex_socket"), ("socket cap", "hex_socket"), ("socket head", "hex_socket"),
    ("hex socket", "hex_socket"), ("allen", "hex_socket"),
    ("hex head", "hex_head"), ("hex hd", "hex_head"), ("hexagon", "hex_head"), ("hex", "hex_head"),
    ("pozi", "pozidriv"), ("pz", "pozidriv"), ("phil", "phillips"),
    ("counter sunk", "countersunk"), ("c/sunk", "countersunk"), ("csk", "countersunk"),
    ("aluminium", "aluminum"), ("alu", "aluminum"),
    ("o-ring", "o_ring"), ("o ring", "o_ring"), ("oring", "o_ring"),
    ("scrw", "screw"), ("scr", "screw"), ("brg", "bearing"), ("wshr", "washer"),
    ("gray", "grey"), ("l/h", "lh"), ("r/h", "rh"), ("inches", "in"), ("inch", "in"),
]
_ALIAS_RES = [(re.compile(r"(?<![\w/])" + re.escape(p) + r"(?![\w/])"), r) for p, r in ALIASES]

FAMILY = {"screw", "bolt", "nut", "washer", "bearing", "cover", "gasket", "seal", "o_ring", "motor",
          "valve", "pump", "cable", "hose", "filter", "fuse", "relay", "sensor", "spring", "pin", "rivet",
          "bracket", "plate", "belt", "fitting", "pipe", "clamp", "switch", "gear", "shaft", "coupling",
          "bushing", "stud", "anchor", "insert", "cap", "housing", "panel", "contactor", "breaker",
          "paint", "glove", "lamp", "tube", "nozzle", "wheel", "chain", "sprocket", "handle", "hinge"}
CATEGORIES = {
    "drive": {"torx", "phillips", "pozidriv", "slotted", "hex_socket"},
    "head": {"pan", "countersunk", "button", "flat", "cheese", "hex_head", "dome"},
    "material": {"steel", "stainless_steel", "brass", "aluminum", "nylon", "copper", "plastic", "rubber",
                 "titanium", "pvc", "ptfe", "epdm", "nbr", "viton", "bronze", "cast_iron", "zinc"},
    "finish": {"zinc_plated", "galvanized", "black_oxide", "anodized", "passivated", "painted",
               "chrome_plated", "nickel_plated"},
    "color": {"red", "blue", "black", "white", "green", "yellow", "grey", "orange"},
}
POSITION = {"left", "right", "lh", "rh", "upper", "lower", "front", "rear", "inner", "outer", "top",
            "bottom", "inlet", "outlet"}
STOP = {"the", "of", "for", "with", "and", "pc", "pcs", "piece", "pieces", "part", "pn", "sku", "no",
        "nr", "item", "type", "a", "an", "in", "x", "to", "w"}
VAGUE = {"assorted", "various", "misc", "miscellaneous", "kit", "set", "approx", "approximately", "ca",
         "generic", "asst", "mixed", "similar", "tbd", "unknown", "etc", "approx"}

SET_FIELDS = ["family", "variant", "drive", "head", "material", "finish", "color",
              "dims", "thread", "grade", "nums", "special"]
SPEC_FIELDS = ("dims", "thread", "grade", "nums")


# --------------------------------------------------------------------------- fingerprint
@dataclass
class Fingerprint:
    raw: str
    norm: str
    family: frozenset = frozenset()
    variant: frozenset = frozenset()
    drive: frozenset = frozenset()
    head: frozenset = frozenset()
    material: frozenset = frozenset()
    finish: frozenset = frozenset()
    color: frozenset = frozenset()
    dims: frozenset = frozenset()      # ordered dimension strings, e.g. "10x20mm", "m8x30" (never reordered)
    thread: frozenset = frozenset()    # "m8"
    grade: frozenset = frozenset()     # "8.8", "a2", "70", "gr5", "aisi316"
    nums: frozenset = frozenset()      # bare numbers with no unit (kept: significant, meaning unknown)
    special: frozenset = frozenset()   # fractions / ranges: kept raw, flagged uncertain
    codes: frozenset = frozenset()
    quantities: dict = field(default_factory=dict)  # dim -> tuple(sorted canonical values)
    desc: tuple = ()     # free-text words in original order (family nouns + unknown words)
    words: tuple = ()    # all alphabetic tokens in order (for descriptive similarity only)
    flags: tuple = ()    # uncertainty flags

    def has_spec(self) -> bool:
        return bool(self.quantities or self.codes or any(getattr(self, f) for f in SPEC_FIELDS))

    def canonical(self, skip=()) -> str:
        parts = []
        for f in SET_FIELDS + ["codes"]:
            if f in skip:
                continue
            v = getattr(self, f)
            if v:
                parts.append(f"{f}=" + ",".join(sorted(v)))
        if "quantities" not in skip:
            for d in sorted(self.quantities):
                parts.append(f"{d}=" + ",".join(self.quantities[d]))
        if "desc" not in skip and self.desc:
            parts.append("desc=" + " ".join(self.desc))
        return "|".join(parts)

    def to_dict(self) -> dict:
        d = {"normalized": self.norm}
        for f in SET_FIELDS + ["codes"]:
            v = getattr(self, f)
            if v:
                d[f] = sorted(v)
        if self.quantities:
            d["quantities"] = {k: list(v) for k, v in sorted(self.quantities.items())}
        if self.desc:
            d["desc_words"] = list(self.desc)
        if self.flags:
            d["uncertain"] = list(self.flags)
        return d


def _dec(s: str, mult: Decimal = Decimal(1)) -> str:
    v = (Decimal(s) * mult).normalize()
    out = format(v, "f")
    return out.rstrip("0").rstrip(".") if "." in out else out


def normalize(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").lower()
    s = s.replace("×", "x").replace("–", "-").replace("—", "-").replace("ø", " dia ")
    s = re.sub(r"(\d)\s*(?:\"|'')", r"\1 in", s)                       # 1/4" -> 1/4 in
    s = re.sub(r"[^a-z0-9./\-_~\s]", " ", s)                            # drop other punctuation
    s = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", s)                           # keep decimal points only
    s = re.sub(r"(?<![a-z0-9])-|-(?![a-z0-9])", " ", s)                 # keep inner hyphens only
    s = re.sub(r"\s+", " ", s).strip()
    # repeated unit handling: "10 mm/MM", "10mm/mm" -> "10 mm"
    s = re.sub(r"\b(" + UNIT_RE + r")(?:\s*/\s*\1\b)+", r"\1", s)
    for rx, rep in _ALIAS_RES:
        s = rx.sub(rep, s)
    return re.sub(r"\s+", " ", s).strip()


_NUM = r"\d+(?:\.\d+)?"
RX_PREFIX_CODE = re.compile(r"\b(?:pn|sku|art|ref|code)\s*[-.#]?\s*([a-z0-9][a-z0-9\-]*\d[a-z0-9\-]*)\b")
RX_RANGE = re.compile(r"(?<![\w.])(" + _NUM + r")\s*(?:-|to|~)\s*(" + _NUM + r")\s*(" + UNIT_RE + r")\b")
RX_FRACTION = re.compile(r"(?<![\w./])(?:(\d+)[\s-])?(\d+)/(\d+)(?:\s*(" + UNIT_RE + r")\b)?")
RX_DIMS = re.compile(r"(?<![\w.])(m)?(" + _NUM + r")((?:\s*x\s*" + _NUM + r"){1,2})\s*(mm|cm|m|in)?\b")
RX_THREAD = re.compile(r"\bm(" + _NUM + r")\b")
RX_GRADE_PC = re.compile(r"(?:\b(?:gr|grade|class)\s*)?(?<![\d.])(4\.6|4\.8|5\.6|5\.8|6\.8|8\.8|9\.8|10\.9|12\.9)"
                         r"(?![\d.])(?!\s*(?:" + UNIT_RE + r")\b)")
RX_GRADE_A = re.compile(r"\b(a[24])(?:-(50|70|80))?\b")
RX_GRADE_GR = re.compile(r"\b(?:gr|grade)\s*(\d+[a-z]?)\b")
RX_GRADE_AISI = re.compile(r"\b(?:aisi\s*)?(304l?|316l?)\b(?!\s*(?:" + UNIT_RE + r")\b)")
RX_HYPHEN_CODE = re.compile(r"(?<!\S)(?=\S*\d)(?=\S*[a-z])[a-z0-9]+(?:-[a-z0-9]+)+(?!\S)")
RX_QTY = re.compile(r"(?<![\w.])(" + _NUM + r")\s*(" + UNIT_RE + r")\b")
RX_BARE = re.compile(r"(?<![\w.])(" + _NUM + r")(?![\w.])")
RX_VARIANT = re.compile(r"^[a-z]{1,3}/[a-z]{1,3}$")


def _code(tok: str) -> str:
    return re.sub(r"[-.]", "", tok)


def parse(text: str) -> Fingerprint:
    norm = normalize(text)
    s = " " + norm + " "
    flags, codes, special, dims, thread, grade, nums = [], set(), set(), set(), set(), set(), set()
    qty = defaultdict(set)

    def cut(rx, fn):
        nonlocal s
        def _r(m):
            fn(m)
            return " "
        s = rx.sub(_r, s)

    cut(RX_PREFIX_CODE, lambda m: codes.add(_code(m.group(1))))
    def _range(m):
        special.add(f"range:{m.group(1)}-{m.group(2)}{m.group(3)}"); flags.append("range")
    cut(RX_RANGE, _range)
    def _frac(m):
        whole = (m.group(1) + " ") if m.group(1) else ""
        special.add(f"frac:{whole}{m.group(2)}/{m.group(3)}{m.group(4) or ''}"); flags.append("fraction")
    cut(RX_FRACTION, _frac)
    def _dims(m):
        vals = [m.group(2)] + re.findall(_NUM, m.group(3))
        unit = m.group(4) or ""
        if m.group(1):                                  # metric thread form M8x30: keep literal order
            dims.add("m" + "x".join(_dec(v) for v in vals))
        elif unit in ("cm", "m"):
            mult = UNITS[unit][1]
            dims.add("x".join(_dec(v, mult) for v in vals) + "mm")
        else:
            dims.add("x".join(_dec(v) for v in vals) + unit)
    cut(RX_DIMS, _dims)
    cut(RX_THREAD, lambda m: thread.add("m" + _dec(m.group(1))))
    cut(RX_GRADE_PC, lambda m: grade.add(m.group(1)))
    def _ga(m):
        grade.add(m.group(1))
        if m.group(2):
            grade.add(m.group(2))
    cut(RX_GRADE_A, _ga)
    cut(RX_GRADE_GR, lambda m: grade.add("gr" + m.group(1)))
    cut(RX_GRADE_AISI, lambda m: grade.add("aisi" + m.group(1)))
    cut(RX_HYPHEN_CODE, lambda m: codes.add(_code(m.group(0))))
    def _q(m):
        dim, mult = UNITS[m.group(2)]
        qty[dim].add(_dec(m.group(1), mult))
    cut(RX_QTY, _q)
    def _bare(m):
        v = m.group(1)
        if "." not in v and len(v) >= 4:
            codes.add(v)
        else:
            nums.add(_dec(v))
    cut(RX_BARE, _bare)

    cat = {k: set() for k in CATEGORIES}
    family, variant, desc, words = [], set(), [], []
    for tok in s.split():
        if any(c.isdigit() for c in tok):
            codes.add(_code(tok)); continue
        if tok in STOP:
            continue
        if tok in VAGUE:
            flags.append(f"vague term '{tok}'"); words.append(tok); continue
        if RX_VARIANT.match(tok) or tok in POSITION:
            variant.add(tok); words.append(tok); continue
        hit = next((k for k, v in CATEGORIES.items() if tok in v), None)
        if hit:
            cat[hit].add(tok); words.append(tok); continue
        sing = tok
        if tok not in FAMILY:
            for cut_n in (1, 2):
                if tok.endswith("s") and tok[:-cut_n] in FAMILY:
                    sing = tok[:-cut_n]; break
        if sing in FAMILY:
            family.append(sing); desc.append(sing); words.append(sing); continue
        desc.append(tok); words.append(tok)

    return Fingerprint(
        raw=text, norm=norm, family=frozenset(family), variant=frozenset(variant),
        drive=frozenset(cat["drive"]), head=frozenset(cat["head"]), material=frozenset(cat["material"]),
        finish=frozenset(cat["finish"]), color=frozenset(cat["color"]), dims=frozenset(dims),
        thread=frozenset(thread), grade=frozenset(grade), nums=frozenset(nums), special=frozenset(special),
        codes=frozenset(c for c in codes if c), quantities={k: tuple(sorted(v)) for k, v in qty.items()},
        desc=tuple(desc), words=tuple(words), flags=tuple(dict.fromkeys(flags)))


# --------------------------------------------------------------------------- comparison
@dataclass
class Decision:
    label: str
    similarity: float
    reason: str
    a: Fingerprint
    b: Fingerprint

    def to_dict(self):
        return {"label": self.label, "similarity": self.similarity, "reason": self.reason,
                "attributes_a": self.a.to_dict(), "attributes_b": self.b.to_dict()}


def similarity(wa, wb) -> float:
    """Descriptive similarity of word sequences (NOT a probability of identity)."""
    if not wa and not wb:
        return 0.0
    sa, sb = set(wa), set(wb)
    jac = len(sa & sb) / len(sa | sb)
    seq = SequenceMatcher(None, " ".join(wa), " ".join(wb)).ratio()
    return round((jac + seq) / 2, 3)


def _fmt(v):
    return "{" + ", ".join(sorted(v)) + "}" if v else "-"


def compare(a, b) -> Decision:
    fa = a if isinstance(a, Fingerprint) else parse(a)
    fb = b if isinstance(b, Fingerprint) else parse(b)
    conflicts, missing, matched, uncertain = [], [], [], []

    # 1. part codes
    if fa.codes and fb.codes:
        if fa.codes & fb.codes:
            matched.append("code " + _fmt(fa.codes & fb.codes))
            if fa.codes != fb.codes:
                missing.append(f"codes only partly overlap ({_fmt(fa.codes)} vs {_fmt(fb.codes)})")
        else:
            conflicts.append(f"part code {_fmt(fa.codes)} vs {_fmt(fb.codes)}")
    elif fa.codes or fb.codes:
        missing.append("part code on one side only")

    # 2. typed quantities (already unit-normalized)
    for d in sorted(set(fa.quantities) | set(fb.quantities)):
        va, vb = set(fa.quantities.get(d, ())), set(fb.quantities.get(d, ()))
        if va and vb:
            if va == vb:
                matched.append(f"{d}={_fmt(va)}")
            elif va - vb and vb - va:
                conflicts.append(f"{d} {_fmt(va)} vs {_fmt(vb)}")
            else:
                missing.append(f"{d} partly specified ({_fmt(va)} vs {_fmt(vb)})")
        else:
            missing.append(f"{d} on one side only")
    for d1, d2 in INCOMPARABLE:
        if (d1 in fa.quantities and d2 in fb.quantities) or (d2 in fa.quantities and d1 in fb.quantities):
            uncertain.append(f"incomparable units {d1} vs {d2} (no conversion assumed)")

    # 3. categorical + structural sets
    for f in SET_FIELDS:
        sa, sb = getattr(fa, f), getattr(fb, f)
        if sa and sb:
            if sa == sb:
                matched.append(f"{f}={_fmt(sa)}")
            elif sa - sb and sb - sa:
                conflicts.append(f"{f} {_fmt(sa)} vs {_fmt(sb)}")
            else:
                missing.append(f"{f} partly specified ({_fmt(sa)} vs {_fmt(sb)})")
        elif sa or sb:
            missing.append(f"{f} '{_fmt(sa or sb)}' on one side only")

    for side, fp in (("A", fa), ("B", fb)):
        for fl in fp.flags:
            uncertain.append(f"{side}: {fl}")

    sim = similarity(fa.words, fb.words)

    # HARD VETO: explicit comparable conflicts decide before any similarity is consulted.
    if conflicts:
        return Decision(UNIQ, sim, "VETO conflict: " + "; ".join(conflicts), fa, fb)

    da, db = set(fa.desc), set(fb.desc)
    shared_desc = da & db
    if shared_desc - set(fa.family):
        matched.append("shared words " + _fmt(shared_desc - set(fa.family)))
    code_match = bool(fa.codes & fb.codes)
    ev = lambda: "; evidence: " + ", ".join(matched) if matched else ""

    if not missing and not uncertain and da == db:
        evidence = (bool(fa.family) and fa.has_spec()) or code_match
        if fa.desc != fb.desc:
            return Decision(POSS, sim, "same words but free-text order differs "
                            f"('{' '.join(fa.desc)}' vs '{' '.join(fb.desc)}'); reorder not auto-accepted" + ev(), fa, fb)
        if evidence:
            return Decision(DUP, sim, "all explicit attributes identical after normalization" + ev(), fa, fb)
        return Decision(POSS, sim, "identical description but insufficient identity evidence "
                        "(needs family + explicit spec, or matching part code)" + ev(), fa, fb)

    if not matched and sim < 0.75:
        return Decision(UNIQ, sim, "no shared identity evidence", fa, fb)

    if uncertain:
        return Decision(POSS, sim, "uncertain specification - review: " + "; ".join(uncertain)
                        + ("; " + "; ".join(missing) if missing else "") + ev(), fa, fb)

    if da == db:
        return Decision(POSS, sim, "no conflict but missing/partial attributes: " + "; ".join(missing) + ev(), fa, fb)

    diff_a, diff_b = da - db, db - da
    typos = [(x, y) for x in diff_a for y in diff_b
             if min(len(x), len(y)) >= 4 and SequenceMatcher(None, x, y).ratio() >= 0.75]
    covered = {x for x, _ in typos} | {y for _, y in typos}
    if typos and covered >= (diff_a | diff_b):
        return Decision(POSS, sim, "possible spelling variant " + ", ".join(f"'{x}'~'{y}'" for x, y in typos)
                        + ("; " + "; ".join(missing) if missing else "") + ev(), fa, fb)
    if (fa.family & fb.family) or code_match:
        if sim >= 0.4:
            return Decision(POSS, sim, f"same family/specs but description differs ({_fmt(diff_a)} vs "
                            f"{_fmt(diff_b)})" + ("; " + "; ".join(missing) if missing else "") + ev(), fa, fb)
        return Decision(UNIQ, sim, f"same family but descriptions differ substantially ({_fmt(diff_a)} vs "
                        f"{_fmt(diff_b)})", fa, fb)
    if sim >= 0.75:
        return Decision(POSS, sim, "descriptions similar, identity unconfirmed" + ev(), fa, fb)
    return Decision(UNIQ, sim, "insufficient shared identity evidence" + ev(), fa, fb)


# --------------------------------------------------------------------------- blocking
def _deletions(w: str):
    return {w[:i] + w[i + 1:] for i in range(len(w))}


def block_keys(fp: Fingerprint):
    keys = {"sig:" + fp.canonical()}
    for c in fp.codes:
        keys.add("code:" + c)
    if fp.family or fp.has_spec():
        keys.add("core:" + fp.canonical(skip=("variant", "codes")))           # missing prefix / code
    if fp.has_spec():
        keys.add("attr:" + fp.canonical(skip=("family", "desc", "codes", "variant")))  # typo'd family/desc
    if fp.family and fp.has_spec():   # missing finish/colour/head/drive: family + hard specs only
        keys.add("spec:" + fp.canonical(skip=("variant", "codes", "finish", "color", "head", "drive", "desc")))
    for w in set(fp.desc):
        if len(w) >= 3:
            keys.add("w:" + w)
        if len(w) >= 5:
            keys.update("d:" + x for x in _deletions(w))
            keys.add("d:" + w)
    return keys


def candidate_pairs(fps, cap=100):
    """Inverted-index blocking. Returns (pairs, stats). Exact-signature blocks use star
    (representative) edges; other buckets larger than `cap` are skipped and reported."""
    t0 = time.perf_counter()
    index = defaultdict(list)
    for i, fp in enumerate(fps):
        for k in block_keys(fp):
            index[k].append(i)
    pairs, skipped, rep_blocks = set(), [], 0
    for k, ids in index.items():
        if len(ids) < 2:
            continue
        if k.startswith("sig:"):
            rep_blocks += 1
            r = ids[0]
            pairs.update((r, j) for j in ids[1:])
            continue
        if len(ids) > cap:
            skipped.append((k, len(ids)))
            continue
        for x in range(len(ids)):
            for y in range(x + 1, len(ids)):
                pairs.add((ids[x], ids[y]))
    stats = {"index_keys": len(index), "candidate_pairs": len(pairs), "skipped_blocks": len(skipped),
             "skipped_block_examples": sorted(skipped, key=lambda t: -t[1])[:10],
             "exact_signature_blocks": rep_blocks, "blocking_seconds": round(time.perf_counter() - t0, 3)}
    return pairs, stats


# --------------------------------------------------------------------------- batch scan
def read_names(path):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        return []
    header = [h.strip().lower() for h in rows[0]]
    for col in ("name", "material_name", "description", "material", "text"):
        if col in header:
            ci = header.index(col)
            return [r[ci] if ci < len(r) else "" for r in rows[1:]]
    return [r[0] if r else "" for r in rows]


# --------------------------------------------------------------------------- field evidence
def field_status(fa: Fingerprint, fb: Fingerprint):
    """Side-by-side attribute table: (field, value_a, value_b, status) with status in
    match | conflict | partial | one-side. Uses the same rules as compare()."""
    rows = []
    def add(name, sa, sb):
        sa, sb = set(sa), set(sb)
        if not sa and not sb:
            return
        if sa and sb:
            st = "match" if sa == sb else ("conflict" if (sa - sb and sb - sa) else "partial")
        else:
            st = "one-side"
        rows.append((name, ", ".join(sorted(sa)), ", ".join(sorted(sb)), st))
    add("codes", fa.codes, fb.codes)
    for d in sorted(set(fa.quantities) | set(fb.quantities)):
        add(d, fa.quantities.get(d, ()), fb.quantities.get(d, ()))
    for f in SET_FIELDS:
        add(f, getattr(fa, f), getattr(fb, f))
    if fa.desc or fb.desc:
        rows.append(("description", " ".join(fa.desc), " ".join(fb.desc),
                     "match" if fa.desc == fb.desc else "differs"))
    return rows


# --------------------------------------------------------------------------- canonical names
QTY_UNIT = {"length_mm": "MM", "length_in": "IN", "power_w": "W", "voltage_v": "V", "current_a": "A",
            "mass_g": "G", "volume_ml": "ML", "pressure_bar": "BAR", "pressure_psi": "PSI",
            "speed_rpm": "RPM", "freq_hz": "HZ", "torque_nm": "NM"}


def canonical_name(fp: Fingerprint):
    """Standardized name from explicit attributes only. Returns (name | None, note).
    Never invents attributes; refuses (None) when the record is uncertain or ambiguous."""
    if fp.flags:
        return None, "human review required: uncertain specification (" + ", ".join(fp.flags) + ")"
    if not fp.family:
        return None, "human review required: no recognised part family"
    for d, v in fp.quantities.items():
        if len(v) > 1:
            return None, f"human review required: several {d} values ({', '.join(v)}) in one record"
    for f in ("drive", "head", "material", "finish", "color", "thread", "dims"):
        if len(getattr(fp, f)) > 1:
            return None, f"human review required: several {f} values in one record"
    up = lambda s: s.replace("_", " ").upper()
    parts = [up(" ".join(fp.desc))]
    for f in ("variant", "drive", "head", "material"):
        if getattr(fp, f):
            parts.append(up(" ".join(sorted(getattr(fp, f)))))
    for f in ("thread", "dims"):
        if getattr(fp, f):
            parts.append(up(" ".join(sorted(getattr(fp, f)))))
    for d in sorted(fp.quantities):
        parts.append(f"{fp.quantities[d][0]} {QTY_UNIT.get(d, d.upper())}")
    if fp.grade:
        parts.append("GR " + up(" ".join(sorted(fp.grade))))
    if fp.nums:
        parts.append("NO " + " ".join(sorted(fp.nums)))
    for f in ("finish", "color"):
        if getattr(fp, f):
            parts.append(up(" ".join(sorted(getattr(fp, f)))))
    if fp.codes:
        parts.append("PN " + up(" ".join(sorted(fp.codes))))
    return " | ".join(parts), "generated from explicit attributes only"


def cluster_canonical(fps):
    """Canonical name for a confirmed cluster: only if all members share one typed signature."""
    sigs = {fp.canonical() for fp in fps}
    if len(sigs) != 1:
        return None, "human review required: members do not share one specification signature"
    return canonical_name(fps[0])


# --------------------------------------------------------------------------- conflict-aware clustering
def _profile(fp: Fingerprint) -> dict:
    p = {f: frozenset(getattr(fp, f)) for f in SET_FIELDS + ["codes"] if getattr(fp, f)}
    for d, v in fp.quantities.items():
        p["q:" + d] = frozenset(v)
    if fp.desc:
        p["desc"] = frozenset([" ".join(fp.desc)])
    if fp.flags:
        p["flags"] = frozenset(fp.flags)
    return p


class ConstrainedDSU:
    """Union-Find where each root carries the combined specification profile of its cluster
    and the set of records it must never join (cannot-link from hard-veto decisions).
    A merge happens only along a confirmed duplicate edge AND only if the combined profile
    is consistent and no cannot-link pair would end up in one cluster. Not blindly transitive."""

    def __init__(self, fps, cannot_link=()):
        self.parent = list(range(len(fps)))
        self.members = {i: [i] for i in range(len(fps))}
        self.profile = {i: _profile(fp) for i, fp in enumerate(fps)}
        self.cl = defaultdict(set)
        for i, j in cannot_link:
            self.cl[i].add(j); self.cl[j].add(i)
        self.rejected = []

    def find(self, x):
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def check(self, ra, rb):
        pa, pb = self.profile[ra], self.profile[rb]
        for k in sorted(set(pa) | set(pb)):
            if k in pa and k in pb:
                if pa[k] != pb[k]:
                    return f"combined spec conflict on {k}: {_fmt(pa[k])} vs {_fmt(pb[k])}"
            else:
                return f"unequal specification coverage: '{k}' only in one cluster"
        small, other = (ra, rb) if len(self.members[ra]) <= len(self.members[rb]) else (rb, ra)
        for m in self.members[small]:
            for n in self.cl[m]:
                if self.find(n) == other:
                    return f"cannot-link: records {m + 1} and {n + 1} have a vetoed hard conflict"
        return None

    def union(self, a, b, why=""):
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return True
        reason = self.check(ra, rb)
        if reason:
            self.rejected.append((a, b, reason))
            return False
        if len(self.members[ra]) < len(self.members[rb]):
            ra, rb = rb, ra
        self.parent[rb] = ra
        self.members[ra].extend(self.members.pop(rb))
        self.profile.pop(rb)
        return True

    def clusters(self):
        return [sorted(m) for m in self.members.values() if len(m) > 1]


def cluster_records(fps, dup_edges, cannot_link=()):
    """dup_edges: iterable of (i, j) confirmed duplicates. Possible duplicates must NOT be passed."""
    dsu = ConstrainedDSU(fps, cannot_link)
    for i, j in dup_edges:
        dsu.union(i, j)
    return sorted(dsu.clusters(), key=lambda m: (-len(m), m[0])), dsu.rejected


# --------------------------------------------------------------------------- batch analysis
def analyze(names, cap=100):
    """Parse once -> block -> compare candidates -> constrained clustering. No data is modified."""
    t0 = time.perf_counter()
    fps = [parse(n) for n in names]
    t_parse = time.perf_counter() - t0
    pairs, stats = candidate_pairs(fps, cap)
    t1 = time.perf_counter()
    results, counts = [], {l: 0 for l in LABELS}
    for i, j in sorted(pairs):
        d = compare(fps[i], fps[j])
        counts[d.label] += 1
        results.append((i, j, d))
    t_cmp = time.perf_counter() - t1
    t2 = time.perf_counter()
    dup = [(i, j) for i, j, d in results if d.label == DUP]
    veto = [(i, j) for i, j, d in results if d.reason.startswith("VETO")]
    clusters, rejected = cluster_records(fps, dup, veto)
    cl_out = []
    for cid, mem in enumerate(clusters, 1):
        name, note = cluster_canonical([fps[m] for m in mem])
        cl_out.append({"cluster_id": f"C{cid:05d}", "members": mem, "canonical_name": name, "note": note})
    n = len(names)
    stats.update({"rows": n, "all_pairs": n * (n - 1) // 2, "assessed_counts": counts,
                  "parse_seconds": round(t_parse, 3), "compare_seconds": round(t_cmp, 3),
                  "cluster_seconds": round(time.perf_counter() - t2, 3),
                  "clusters": len(cl_out), "rejected_merges": len(rejected),
                  "reduction_percent": round(100 * (1 - len(pairs) / max(1, n * (n - 1) // 2)), 4),
                  "note": "Pairs not listed were NOT retrieved by blocking: they are unassessed, not 'unique'."})
    return {"names": names, "fps": fps, "results": results, "clusters": cl_out,
            "rejected": rejected, "stats": stats}


def write_pairs_csv(an, out_path, include_unique=False):
    order = {DUP: 0, POSS: 1, UNIQ: 2}
    rows = [(order[d.label], -d.similarity, i, j, d) for i, j, d in an["results"]
            if d.label != UNIQ or include_unique]
    rows.sort(key=lambda r: r[:4])
    names = an["names"]
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["row_a", "row_b", "name_a", "name_b", "label", "similarity", "reason"])
        for *_, i, j, d in rows:
            w.writerow([i + 1, j + 1, names[i], names[j], d.label, d.similarity, d.reason])
    return len(rows)


def write_clusters_csv(an, out_path):
    names, fps = an["names"], an["fps"]
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["cluster_id", "row", "name", "canonical_name", "cluster_size", "specification", "note"])
        for c in an["clusters"]:
            for m in c["members"]:
                w.writerow([c["cluster_id"], m + 1, names[m], c["canonical_name"] or "REVIEW REQUIRED",
                            len(c["members"]), fps[m].canonical(), c["note"]])
        for a, b, reason in an["rejected"]:
            w.writerow(["REJECTED_MERGE", f"{a + 1}+{b + 1}", f"{names[a]} || {names[b]}", "", "", "", reason])


def _guard(in_path, *outs):
    for o in outs:
        if o and os.path.abspath(in_path) == os.path.abspath(o):
            raise SystemExit("Refusing to overwrite the input file; choose a different output path.")


def scan(in_path, out_path, cap=100, include_unique=False, clusters_path=None):
    _guard(in_path, out_path, clusters_path)
    an = analyze(read_names(in_path), cap)
    an["stats"]["written_rows"] = write_pairs_csv(an, out_path, include_unique)
    if clusters_path:
        write_clusters_csv(an, clusters_path)
    return an["stats"]


# --------------------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description="PartGuard material-name dedup engine")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("compare", help="compare two names")
    c.add_argument("a"); c.add_argument("b")
    p = sub.add_parser("parse", help="show the typed fingerprint of a name")
    p.add_argument("text")
    s = sub.add_parser("scan", help="batch scan a CSV (column 'name' or first column)")
    s.add_argument("input"); s.add_argument("output")
    s.add_argument("--cap", type=int, default=100, help="max generic bucket size (default 100)")
    s.add_argument("--all", action="store_true", help="also write assessed 'unique' pairs")
    s.add_argument("--clusters", help="also write conflict-aware cluster CSV to this path")
    nm = sub.add_parser("name", help="standardized (canonical) name preview")
    nm.add_argument("text")
    args = ap.parse_args(argv)
    import json
    if args.cmd == "name":
        n, note = canonical_name(parse(args.text))
        print(n or "REVIEW REQUIRED", "-", note)
    elif args.cmd == "compare":
        d = compare(args.a, args.b)
        print(f"LABEL      : {d.label}\nSIMILARITY : {d.similarity}  (descriptive, not a probability)\n"
              f"REASON     : {d.reason}")
        if d.label == DUP:
            print("CANONICAL  :", canonical_name(d.a)[0] or "REVIEW REQUIRED")
        print("A:", json.dumps(d.a.to_dict(), ensure_ascii=False))
        print("B:", json.dumps(d.b.to_dict(), ensure_ascii=False))
    elif args.cmd == "parse":
        print(json.dumps(parse(args.text).to_dict(), indent=2, ensure_ascii=False))
    else:
        print(json.dumps(scan(args.input, args.output, args.cap, args.all, args.clusters), indent=2))


if __name__ == "__main__":
    main()
