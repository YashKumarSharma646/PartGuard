#!/usr/bin/env python3
"""PartGuard industrial dashboard (stdlib http.server, no external JS/CSS).
Run: python web3d.py  ->  http://127.0.0.1:8765
Tabs: Overview | Compare | Bulk analysis | Human review | Evaluation. Floating 3D wireframe parts in the background.
Nothing here modifies the material master: bulk analysis works on an uploaded copy, exports are new files."""
import csv
import io
import json
import os
import sys
import tempfile
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import partguard as pg

HERE = os.path.dirname(os.path.abspath(__file__))
REVIEW_FILE = os.path.join(HERE, "review_decisions.json")
STATE = {}


# ----------------------------------------------------------------------------- review persistence
def record_review(a, b, decision, note=""):
    """Record a human decision locally (JSON). An approval can never override an explicit hard
    conflict: those need corrected source data and revalidation. Nothing is merged."""
    if decision not in ("approve", "reject"):
        return False, "decision must be approve or reject"
    d = pg.compare(a, b)
    if decision == "approve" and d.reason.startswith("VETO"):
        return False, ("refused: explicit specification conflict (" + d.reason[len("VETO conflict: "):] +
                       "). Correct the source data and revalidate; approval cannot override a conflict.")
    data = []
    if os.path.exists(REVIEW_FILE):
        with open(REVIEW_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
    data.append({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "name_a": a, "name_b": b, "decision": decision,
                 "engine_label": d.label, "engine_reason": d.reason, "note": note,
                 "effect": "recorded only - no inventory merge performed"})
    with open(REVIEW_FILE, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    return True, f"{decision} recorded (engine label: {d.label}); no data was merged"


def load_reviews():
    if os.path.exists(REVIEW_FILE):
        with open(REVIEW_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    return []


# ----------------------------------------------------------------------------- analysis helpers
def compare_payload(a, b):
    d = pg.compare(a, b)
    out = d.to_dict()
    out["fields"] = [dict(zip(("field", "a", "b", "status"), r)) for r in pg.field_status(d.a, d.b)]
    if d.label == pg.DUP:
        out["canonical"], out["canonical_note"] = pg.canonical_name(d.a)
    else:
        out["canonical"] = None
        out["canonical_note"] = "no shared canonical name: pair is not a confirmed duplicate"
    out["preview_a"] = pg.canonical_name(d.a)
    out["preview_b"] = pg.canonical_name(d.b)
    return out


def run_bulk(names, source):
    t0 = time.perf_counter()
    an = pg.analyze(names)
    an["stats"]["total_seconds"] = round(time.perf_counter() - t0, 3)
    an["source"] = source
    STATE["bulk"] = an
    return bulk_payload(an)


def bulk_payload(an, limit=400):
    names, fps = an["names"], an["fps"]
    clusters = [{"id": c["cluster_id"], "canonical": c["canonical_name"], "note": c["note"],
                 "members": [{"row": m + 1, "name": names[m]} for m in c["members"]],
                 "spec": fps[c["members"][0]].to_dict()} for c in an["clusters"]]
    poss = sorted(((d.similarity, i, j, d) for i, j, d in an["results"] if d.label == pg.POSS),
                  key=lambda t: -t[0])
    review = [{"row_a": i + 1, "row_b": j + 1, "a": names[i], "b": names[j], "similarity": s, "reason": d.reason}
              for s, i, j, d in poss[:limit]]
    rejected = [{"a": names[a], "b": names[b], "rows": f"{a + 1}+{b + 1}", "reason": r}
                for a, b, r in an["rejected"]]
    return {"source": an["source"], "stats": an["stats"], "clusters": clusters, "possible": review,
            "possible_total": len(poss), "rejected": rejected}


def export_csv(kind):
    an = STATE.get("bulk")
    if not an:
        return b""
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "x.csv")
        if kind == "clusters":
            pg.write_clusters_csv(an, p)
        else:
            pg.write_pairs_csv(an, p)
        with open(p, "rb") as fh:
            return fh.read()


def names_from_csv_text(text):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "upload.csv")
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        return pg.read_names(p)


def evaluation():
    path = os.path.join(HERE, "evaluation_summary.json")
    if not os.path.exists(path):
        import evaluate
        evaluate.run_tests(os.path.join(HERE, "test_pairs.csv"), os.path.join(HERE, "test_results.csv"))
    with open(path, encoding="utf-8") as fh:
        ev = json.load(fh)
    bpath = os.path.join(HERE, "benchmark.json")
    ev["benchmark"] = json.load(open(bpath, encoding="utf-8")) if os.path.exists(bpath) else None
    return ev


def overview():
    an = STATE.get("bulk")
    ev = evaluation()
    s = an["stats"] if an else {}
    c = s.get("assessed_counts", {})
    return {"source": an["source"] if an else None, "records": s.get("rows", 0),
            "dup_pairs": c.get(pg.DUP, 0), "poss_pairs": c.get(pg.POSS, 0), "clusters": s.get("clusters", 0),
            "rejected": s.get("rejected_merges", 0), "candidates": s.get("candidate_pairs", 0),
            "all_pairs": s.get("all_pairs", 0), "reduction": s.get("reduction_percent", 0),
            "seconds": s.get("total_seconds", 0), "unsafe_tests": ev["unsafe_duplicates"],
            "test_accuracy": ev["accuracy"], "tests": ev["n"], "benchmark": ev.get("benchmark")}


# ----------------------------------------------------------------------------- page
PAGE = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>PartGuard - Material Master Intelligence</title><style>
:root{--g:#2fbf71;--a:#f0a030;--r:#e5484d;--bg:#0b1118;--p:rgba(16,25,36,.9);--l:#2a3a4c;--t:#e6edf3;--m:#8aa0b4}
*{box-sizing:border-box}html,body{margin:0;background:var(--bg);color:var(--t);font:14px Segoe UI,system-ui,sans-serif}
canvas{position:fixed;inset:0;z-index:0;opacity:.55}#app{position:relative;z-index:1;max-width:1200px;margin:0 auto;padding:18px}
header{display:flex;align-items:baseline;gap:16px}h1{margin:0;font-size:24px}h1 b{color:var(--a)}.sub{color:var(--m)}
nav{display:flex;gap:6px;margin:14px 0}nav button{background:#16222f;color:var(--t);border:1px solid var(--l);padding:8px 14px;border-radius:8px;cursor:pointer}
nav button.on{background:var(--a);color:#111;border-color:var(--a);font-weight:600}
.panel{background:var(--p);border:1px solid var(--l);border-radius:12px;padding:16px;margin-bottom:14px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px}
.kpi{background:#0f1923;border:1px solid var(--l);border-radius:10px;padding:12px}.kpi .v{font-size:26px;font-weight:700}.kpi .k{color:var(--m);font-size:12px;text-transform:uppercase;letter-spacing:.5px}
input,textarea{width:100%;padding:9px 11px;border-radius:8px;border:1px solid #33475c;background:#0f1923;color:var(--t);font-size:14px}
button.btn{padding:8px 14px;border-radius:8px;border:0;cursor:pointer;background:var(--a);color:#111;font-weight:600;margin:6px 6px 0 0}
button.s{background:#22364a;color:#cfe0f0;font-weight:500}button.ok{background:var(--g)}button.no{background:var(--r);color:#fff}
table{width:100%;border-collapse:collapse;font-size:13px}th,td{padding:6px 8px;border-bottom:1px solid #1e2b39;text-align:left;vertical-align:top}th{color:var(--m);font-weight:600}
.match{color:var(--g)}.conflict{color:var(--r);font-weight:700}.partial,.one-side,.differs{color:var(--a)}
.lab{display:inline-block;padding:2px 8px;border-radius:999px;font-weight:600;font-size:12px}
.L-duplicate{background:var(--g);color:#06210f}.L-possible{background:var(--a);color:#2a1800}.L-unique{background:var(--r);color:#fff}
#verdict{font-size:22px;font-weight:700;margin:10px 0 4px}.mono{font-family:Consolas,monospace}.muted{color:var(--m)}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:12px}.bar{height:22px;border-radius:4px;margin:4px 0}
.scroll{max-height:420px;overflow:auto}.cm td{text-align:center;font-weight:700;width:22%}.canon{font-family:Consolas,monospace;font-size:16px;color:var(--g)}
</style></head><body><canvas id="c"></canvas><div id="app">
<header><h1>Part<b>Guard</b></h1><span class="sub">One screw, five names &mdash; conflict-aware material master intelligence</span></header>
<nav id="nav"></nav><div id="view"></div></div>
<script>
const $=s=>document.querySelector(s),esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const COL={"duplicate":"#2fbf71","possible duplicate":"#f0a030","unique":"#e5484d"};let glow="#5aa0e0";
const lab=l=>`<span class="lab L-${l.split(' ')[0]}">${esc(l)}</span>`;
const api=async(u,o)=>(await fetch(u,o)).json();
const TABS={Overview:ov,Compare:cmpView,"Bulk analysis":bulkView,"Human review":revView,Evaluation:evView};
let cur="Overview";function nav(){$('#nav').innerHTML=Object.keys(TABS).map(t=>`<button class="${t==cur?'on':''}" onclick="go('${t}')">${t}</button>`).join('')}
function go(t){cur=t;nav();TABS[t]()}
async function ov(){const o=await api('/api/overview');const b=o.benchmark;
const k=(v,t,c)=>`<div class="kpi"><div class="v" style="color:${c||'inherit'}">${v}</div><div class="k">${t}</div></div>`;
$('#view').innerHTML=`<div class="panel"><div class="muted">Current dataset: ${esc(o.source)}</div><br><div class="kpis">
${k(o.records.toLocaleString(),'Material records')}${k(o.dup_pairs,'Confirmed duplicate pairs',COL.duplicate)}
${k(o.poss_pairs,'Possible duplicates (review)',COL['possible duplicate'])}${k(o.clusters,'Duplicate clusters',COL.duplicate)}
${k(o.rejected,'Rejected cluster merges')}${k(o.unsafe_tests+' / '+o.tests,'Unsafe duplicate predictions (labelled tests)',o.unsafe_tests?COL.unique:COL.duplicate)}
${k(o.reduction+'%','Comparison reduction')}${k(o.candidates.toLocaleString()+' / '+o.all_pairs.toLocaleString(),'Candidate vs all pairs')}
${k(o.seconds+' s','Processing time')}${k((o.test_accuracy*100).toFixed(1)+'%','Test accuracy')}</div></div>
${b?`<div class="panel"><b>40,000-record synthetic benchmark</b> <span class="muted">(${esc(b.scope)})</span><div class="kpis" style="margin-top:10px">
${k(b.candidate_pairs.toLocaleString(),'Candidates of 799,980,000')}${k(b.reduction_percent+'%','Reduction')}
${k(b.duplicate_clusters,'Clusters')}${k(b.vetoed_pairs_inside_a_cluster,'Vetoed pairs inside a cluster',b.vetoed_pairs_inside_a_cluster?COL.unique:COL.duplicate)}
${k((b.parse_seconds+b.blocking_seconds+b.comparison_seconds+b.cluster_seconds).toFixed(1)+' s','Total runtime')}
${k(b.seeded_pairs.duplicate.retrieved+'/200','Seeded duplicates retrieved')}${k(b.seeded_pairs['possible duplicate'].retrieved+'/200','Seeded possibles retrieved')}</div></div>`:''}`}
const SAMPLES=[["Required 1","10mm torx screw","torx screw 10 mm/MM"],["Required 2","10mm torx screw","11mm torx screw"],
["Required 3","B/T top cover","Top cover"],["Required 4","L/T top cover","B/T top cover"],["Trap A-B","10mm torx screw","Torx screw"],
["Trap B-C","Torx screw","11mm torx screw"],["Grade","Hex Bolt M8 x 30 Gr 8.8 ZP","hex bolt m8x30 10.9"],["kW/W","1.5 kW motor","1500 W motor"],
["Typo","12mm torx scerw","12mm torx screw"],["Fraction","1/4 in hex bolt","6.35mm hex bolt"]];
function cmpView(){$('#view').innerHTML=`<div class="panel"><div class="grid2"><div><div class="muted">Material A</div><input id="a" value="10mm torx screw"></div>
<div><div class="muted">Material B</div><input id="b" value="torx screw 10 mm/MM"></div></div><button class="btn" onclick="cmp()">Compare</button>
${SAMPLES.map((s,i)=>`<button class="btn s" onclick="ld(${i})">${s[0]}</button>`).join('')}<div id="res"></div></div>
<div class="panel"><b>Standardized naming preview</b> <span class="muted">for a newly entered material</span><input id="nn" placeholder="e.g. hex bolt M8x30 gr 8.8 zinc plated" oninput="pv()"><div id="pvo" style="margin-top:8px"></div></div>`;cmp()}
function ld(i){$('#a').value=SAMPLES[i][1];$('#b').value=SAMPLES[i][2];cmp()}
async function pv(){const r=await api('/api/name?text='+encodeURIComponent($('#nn').value));
$('#pvo').innerHTML=r.name?`<span class="canon">${esc(r.name)}</span>`:`<span style="color:var(--a)">REVIEW REQUIRED</span> <span class="muted">${esc(r.note)}</span>`}
async function cmp(){const d=await api('/api/compare?a='+encodeURIComponent($('#a').value)+'&b='+encodeURIComponent($('#b').value));glow=COL[d.label];
$('#res').innerHTML=`<div id="verdict" style="color:${COL[d.label]}">${d.label.toUpperCase()}</div>
<div class="muted">Descriptive similarity ${d.similarity} (not a probability of identity)</div><p>${esc(d.reason)}</p>
<p>Recommended canonical name: ${d.canonical?`<span class="canon">${esc(d.canonical)}</span>`:`<span class="muted">${esc(d.canonical_note)}</span>`}</p>
<table><tr><th>Attribute</th><th>Material A</th><th>Material B</th><th>Status</th></tr>${d.fields.map(f=>`<tr><td>${f.field}</td><td class="mono">${esc(f.a)||'&mdash;'}</td><td class="mono">${esc(f.b)||'&mdash;'}</td><td class="${f.status}">${f.status}</td></tr>`).join('')}</table>`}
async function bulkView(){$('#view').innerHTML=`<div class="panel"><b>Bulk material analysis</b> <span class="muted">CSV with a 'name' column (or first column). Input is never modified.</span><br>
<input type="file" id="f" accept=".csv" style="margin-top:8px"><button class="btn" onclick="up()">Analyze CSV</button>
<button class="btn s" onclick="bl('sample')">Load sample_materials.csv</button><button class="btn s" onclick="bl('trap')">Load transitive trap</button>
<button class="btn s" onclick="bl('canon')">Load 5-name canonical example</button>
<a href="/api/export/clusters.csv"><button class="btn s">Export clusters CSV</button></a><a href="/api/export/review.csv"><button class="btn s">Export review CSV</button></a></div><div id="bo"></div>`;show(await api('/api/bulk'))}
async function up(){const f=$('#f').files[0];if(!f)return;show(await api('/api/bulk',{method:'POST',body:await f.text()}))}
async function bl(k){show(await api('/api/bulk?preset='+k,{method:'POST',body:''}))}
function show(r){if(!r.stats)return;const s=r.stats;$('#bo').innerHTML=`<div class="panel"><b>${esc(r.source)}</b>: ${s.rows} records &middot; ${s.candidate_pairs} candidate pairs of ${s.all_pairs} (${s.reduction_percent}% reduction) &middot;
${s.skipped_blocks} oversized blocks skipped &middot; ${s.total_seconds??'-'} s<br><span class="muted">${esc(s.note)}</span></div>
<div class="panel"><b style="color:var(--g)">Confirmed duplicate clusters (${r.clusters.length})</b><div class="scroll"><table><tr><th>Cluster</th><th>Recommended canonical name</th><th>Members</th></tr>
${r.clusters.map(c=>`<tr><td>${c.id}</td><td>${c.canonical?`<span class="canon">${esc(c.canonical)}</span>`:`<span style="color:var(--a)">REVIEW REQUIRED</span><br><span class="muted">${esc(c.note)}</span>`}</td><td>${c.members.map(m=>`#${m.row} ${esc(m.name)}`).join('<br>')}</td></tr>`).join('')||'<tr><td colspan=3 class="muted">No confirmed clusters. Possible duplicates never merge automatically.</td></tr>'}</table></div></div>
<div class="panel"><b style="color:var(--r)">Rejected merges (${r.rejected.length})</b><table>${r.rejected.map(x=>`<tr><td>#${x.rows}</td><td>${esc(x.a)} &harr; ${esc(x.b)}</td><td class="conflict">${esc(x.reason)}</td></tr>`).join('')||'<tr><td class="muted">none</td></tr>'}</table></div>
<div class="panel"><b style="color:var(--a)">Possible duplicates requiring review (${r.possible_total}${r.possible_total>r.possible.length?', top '+r.possible.length+' shown':''})</b><div class="scroll"><table><tr><th>Rows</th><th>A</th><th>B</th><th>Sim</th><th>Reason</th><th></th></tr>
${r.possible.map((p,i)=>`<tr><td>${p.row_a}/${p.row_b}</td><td>${esc(p.a)}</td><td>${esc(p.b)}</td><td>${p.similarity}</td><td class="muted">${esc(p.reason)}</td>
<td><button class="btn ok" onclick='rv(${JSON.stringify(p.a)},${JSON.stringify(p.b)},"approve",this)'>Approve</button><button class="btn no" onclick='rv(${JSON.stringify(p.a)},${JSON.stringify(p.b)},"reject",this)'>Reject</button></td></tr>`).join('')}</table></div></div>`}
async function rv(a,b,d,el){const r=await api('/api/review',{method:'POST',body:JSON.stringify({a,b,decision:d})});
if(el)el.parentNode.innerHTML=`<span class="${r.ok?'match':'conflict'}">${esc(r.message)}</span>`;return r}
async function revView(){const r=await api('/api/reviews');$('#view').innerHTML=`<div class="panel"><b>Human review</b> <span class="muted">Decisions are stored locally in review_decisions.json. They record intent only; nothing is merged. An approval can never override an explicit specification conflict.</span>
<div class="grid2" style="margin-top:10px"><input id="ra" value="L/T top cover"><input id="rb" value="B/T top cover"></div>
<button class="btn ok" onclick="mr('approve')">Approve as duplicate</button><button class="btn no" onclick="mr('reject')">Reject</button><div id="rmsg" style="margin-top:8px"></div></div>
<div class="panel"><table><tr><th>Time</th><th>A</th><th>B</th><th>Decision</th><th>Engine label</th></tr>${r.map(x=>`<tr><td>${x.time}</td><td>${esc(x.name_a)}</td><td>${esc(x.name_b)}</td><td>${x.decision}</td><td>${lab(x.engine_label)}</td></tr>`).reverse().join('')||'<tr><td class="muted">No decisions yet.</td></tr>'}</table></div>`}
async function mr(d){const r=await rv($('#ra').value,$('#rb').value,d);$('#rmsg').innerHTML=`<span class="${r.ok?'match':'conflict'}">${esc(r.message)}</span>`;if(r.ok)setTimeout(revView,900)}
async function evView(){const e=await api('/api/eval');const L=["duplicate","possible duplicate","unique"];const mx=Math.max(...L.flatMap(x=>L.map(y=>e.matrix[x][y])));
const cell=(x,y)=>{const v=e.matrix[x][y],ok=x==y;const c=ok?'47,191,113':(y=='duplicate'?'229,72,77':'240,160,48');return `<td style="background:rgba(${c},${v?0.15+0.7*v/mx:0.03})">${v}</td>`};
const b=e.benchmark;const lg=v=>Math.max(2,100*Math.log10(v)/Math.log10(799980000));
$('#view').innerHTML=`<div class="grid2"><div class="panel"><b>Confusion matrix</b> <span class="muted">(${e.n} labelled pairs, rows = expected)</span>
<table class="cm"><tr><th></th>${L.map(l=>`<th>${l}</th>`).join('')}</tr>${L.map(x=>`<tr><th>${x}</th>${L.map(y=>cell(x,y)).join('')}</tr>`).join('')}</table>
<p>Accuracy <b>${(e.accuracy*100).toFixed(1)}%</b> &middot; Duplicate precision <b>${e.duplicate_precision}</b> &middot; Unsafe duplicate predictions <b style="color:${e.unsafe_duplicates?'var(--r)':'var(--g)'}">${e.unsafe_duplicates}</b></p></div>
<div class="panel"><b>Class-wise metrics</b><table><tr><th>Class</th><th>Precision</th><th>Recall</th><th>F1</th><th>Support</th></tr>
${L.map(l=>{const c=e.per_class[l];return `<tr><td>${lab(l)}</td><td>${c.precision}</td><td>${c.recall}</td><td>${c.f1}</td><td>${c.support}</td></tr>`}).join('')}</table>
<p><b>Risk-weighted penalty</b>: total <b>${e.total_penalty}</b>, average <b>${e.avg_penalty}</b> per pair <span class="muted">(illustrative weights, not money)</span></p>
<table><tr><th>Actual \\ Predicted</th>${L.map(l=>`<th>${l}</th>`).join('')}</tr>${L.map(x=>`<tr><th>${x}</th>${L.map(y=>`<td>${e.penalties[x][y]}</td>`).join('')}</tr>`).join('')}</table></div></div>
${b?`<div class="panel"><b>Brute force vs candidate blocking</b> <span class="muted">(40,000 synthetic records, log scale)</span>
<div class="muted">All pairs: ${b.all_pairs.toLocaleString()}</div><div class="bar" style="width:${lg(b.all_pairs)}%;background:var(--r)"></div>
<div class="muted">Compared candidates: ${b.candidate_pairs.toLocaleString()} (${b.reduction_percent}% reduction)</div><div class="bar" style="width:${lg(b.candidate_pairs)}%;background:var(--g)"></div></div>`:''}
<div class="panel"><b>Test cases</b><div class="scroll"><table><tr><th>#</th><th>Category</th><th>A</th><th>B</th><th>Expected</th><th>Predicted</th><th>Reason</th></tr>
${e.tests.map(t=>`<tr style="${t.correct===true||t.correct==='True'?'':'background:rgba(229,72,77,.15)'}"><td>${t.id}</td><td>${t.category}</td><td>${esc(t.name_a)}</td><td>${esc(t.name_b)}</td><td>${lab(t.expected)}</td><td>${lab(t.actual)}</td><td class="muted">${esc(t.reason)}</td></tr>`).join('')}</table></div></div>`}
// ---- background: tiny 3D wireframe engine
const c=$('#c'),g=c.getContext('2d');function rs(){c.width=innerWidth;c.height=innerHeight}onresize=rs;rs();
function ring(n,r,z){return [...Array(n)].map((_,i)=>{const t=i/n*2*Math.PI;return[r*Math.cos(t),r*Math.sin(t),z]})}
function loop(p,o,E){for(let i=0;i<p.length;i++)E.push([o+i,o+(i+1)%p.length])}
function screw(){const V=[],E=[];V.push(...ring(6,1,-1.6),...ring(6,1,-1.1));loop(V.slice(0,6),0,E);loop(V.slice(6),6,E);for(let i=0;i<6;i++)E.push([i,i+6]);
const s=V.length;for(let i=0;i<=40;i++){const t=i/40*10*Math.PI;V.push([.45*Math.cos(t),.45*Math.sin(t),-1.1+i*.07])}for(let i=0;i<40;i++)E.push([s+i,s+i+1]);return{V,E}}
function nut(){const V=[],E=[];V.push(...ring(6,1,-.35),...ring(6,1,.35),...ring(16,.5,-.35),...ring(16,.5,.35));loop(V.slice(0,6),0,E);loop(V.slice(6,12),6,E);loop(V.slice(12,28),12,E);loop(V.slice(28),28,E);for(let i=0;i<6;i++)E.push([i,i+6]);return{V,E}}
function gear(){const V=[],E=[],n=24;for(const z of[-.25,.25]){const o=V.length;for(let i=0;i<n;i++){const r=i%2?1.25:1,t=i/n*2*Math.PI;V.push([r*Math.cos(t),r*Math.sin(t),z],[r*Math.cos(t+Math.PI/n),r*Math.sin(t+Math.PI/n),z])}loop(V.slice(o),o,E)}for(let i=0;i<n*2;i++)E.push([i,i+n*2]);return{V,E}}
function washer(){const V=[...ring(20,1,0),...ring(20,.5,0)],E=[];loop(V.slice(0,20),0,E);loop(V.slice(20),20,E);return{V,E}}
const M=[screw,nut,gear,washer],P=[...Array(22)].map((_,i)=>({m:M[i%4](),x:(Math.random()-.5)*22,y:(Math.random()-.5)*14,z:6+Math.random()*16,rx:Math.random()*6,ry:Math.random()*6,vx:(Math.random()-.5)*.01,vy:(Math.random()-.5)*.01,dy:(Math.random()-.5)*.005,s:.5+Math.random()*.8}));
function frame(){g.fillStyle='#0b1118';g.fillRect(0,0,c.width,c.height);const f=Math.min(c.width,c.height)*.9;g.strokeStyle=glow;g.lineWidth=1.1;
for(const p of P){p.rx+=p.vx;p.ry+=p.vy;p.y+=p.dy;if(Math.abs(p.y)>8)p.dy*=-1;const cx=Math.cos(p.rx),sx=Math.sin(p.rx),cy=Math.cos(p.ry),sy=Math.sin(p.ry);
const Q=p.m.V.map(([x,y,z])=>{x*=p.s;y*=p.s;z*=p.s;const y1=y*cx-z*sx,z1=y*sx+z*cx,x2=x*cy+z1*sy,Z=-x*sy+z1*cy+p.z;return[c.width/2+(x2+p.x)*f/Z,c.height/2+(y1+p.y)*f/Z]});
g.globalAlpha=Math.max(.12,1-(p.z-6)/18)*.7;g.beginPath();for(const[i,j]of p.m.E){g.moveTo(...Q[i]);g.lineTo(...Q[j])}g.stroke()}g.globalAlpha=1;requestAnimationFrame(frame)}
frame();go('Overview');
</script></body></html>"""

PRESETS = {
    "trap": ["10mm torx screw", "Torx screw", "11mm torx screw"],
    "canon": ["10mm torx screw", "TORX SCREW 10 MM", "torx screw 1cm", "screw torx 10mm", "torx screw 10 mm/MM"],
}


class H(BaseHTTPRequestHandler):
    def _send(self, body, ctype="application/json", extra=None):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, default=str).encode("utf-8")
        self.send_response(200); self.send_header("Content-Type", ctype)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query); g = lambda k: q.get(k, [""])[0]
        if u.path == "/api/compare":
            return self._send(compare_payload(g("a"), g("b")))
        if u.path == "/api/name":
            n, note = pg.canonical_name(pg.parse(g("text")))
            return self._send({"name": n, "note": note})
        if u.path == "/api/overview":
            return self._send(overview())
        if u.path == "/api/bulk":
            return self._send(bulk_payload(STATE["bulk"]) if "bulk" in STATE else {})
        if u.path == "/api/eval":
            return self._send(evaluation())
        if u.path == "/api/reviews":
            return self._send(load_reviews())
        if u.path.startswith("/api/export/"):
            kind = "clusters" if "clusters" in u.path else "review"
            return self._send(export_csv(kind), "text/csv; charset=utf-8",
                              {"Content-Disposition": f"attachment; filename=partguard_{kind}.csv"})
        self._send(PAGE.encode("utf-8"), "text/html; charset=utf-8")

    def do_POST(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        body = self.rfile.read(int(self.headers.get("Content-Length", 0) or 0)).decode("utf-8", "replace")
        if u.path == "/api/bulk":
            preset = q.get("preset", [""])[0]
            if preset == "sample":
                names, src = pg.read_names(os.path.join(HERE, "sample_materials.csv")), "sample_materials.csv"
            elif preset in PRESETS:
                names, src = PRESETS[preset], f"preset: {preset}"
            else:
                names, src = names_from_csv_text(body), "uploaded CSV (copy in memory)"
            return self._send(run_bulk(names, src))
        if u.path == "/api/review":
            d = json.loads(body or "{}")
            ok, msg = record_review(d.get("a", ""), d.get("b", ""), d.get("decision", ""), d.get("note", ""))
            return self._send({"ok": ok, "message": msg})
        self._send({"error": "unknown endpoint"})

    def log_message(self, *a):
        pass


def main():
    port = next((int(a) for a in sys.argv[1:] if a.isdigit()), 8765)
    sample = os.path.join(HERE, "sample_materials.csv")
    if os.path.exists(sample):
        run_bulk(pg.read_names(sample), "sample_materials.csv")
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    print(f"PartGuard dashboard on http://127.0.0.1:{port}  (Ctrl+C to stop)")
    if "--no-browser" not in sys.argv:
        try:
            webbrowser.open(f"http://127.0.0.1:{port}")
        except Exception:
            pass
    srv.serve_forever()


if __name__ == "__main__":
    main()
